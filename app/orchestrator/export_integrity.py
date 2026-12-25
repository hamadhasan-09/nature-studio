"""Recoverable filesystem publication for manually exported packages.

The journal survives a crash until the database transaction has committed.
Only artifacts identified by a journal and matching checksums are removed.
"""
from __future__ import annotations

import json
import re
import shutil
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path

from PIL import Image
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import AuditEvent, ExportBundle, ProductionJob
from app.media.image_ops import sha256_file
from app.services.media_integrity import storage_sha256
from app.storage.base import ObjectStorage
from app.worker.ownership import FileLease, lock_directory

MARKER = ".nature-export.json"
VIDEO = "video_9x16_1080x1920.mp4"
COVER = "cover.jpg"
MANIFEST = "manifest.json"


def write_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)


def validate_package(directory: Path, zip_path: Path, expected_sha: str) -> dict:
    """Verify required files, their manifest hashes and the archived copies."""
    if not zip_path.is_file() or sha256_file(zip_path) != expected_sha:
        raise ValueError("Export ZIP is missing or its checksum changed.")
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    for name, expected in (
        (VIDEO, manifest["video"]["sha256"]),
        (COVER, manifest["cover"]["sha256"]),
    ):
        if not (directory / name).is_file() or sha256_file(directory / name) != expected:
            raise ValueError(f"Export file missing or changed: {name}")
    with Image.open(directory / COVER) as image:
        image.verify()
    if not manifest.get("platform_packages") or manifest.get("auto_published") is not False:
        raise ValueError("Export metadata is incomplete.")
    with zipfile.ZipFile(zip_path) as archive:
        if set(archive.namelist()) != {VIDEO, COVER, MANIFEST} or archive.testzip():
            raise ValueError("Export ZIP contains missing or corrupted entries.")
        import hashlib
        for name in (VIDEO, COVER, MANIFEST):
            digest = hashlib.sha256()
            with archive.open(name) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != sha256_file(directory / name):
                raise ValueError(f"Export ZIP differs from package: {name}")
    return manifest


def _paths(root: Path, journal: dict) -> tuple[Path, Path, str]:
    job_id, version = journal["job_id"], journal["version"]
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,64}", job_id) or not isinstance(version, int) or version < 1:
        raise ValueError("Invalid export journal.")
    return root / f"{job_id}_v{version}", root / f"{job_id}_v{version}.zip", f"exports/{job_id}/bundle_v{version}.zip"


class ExportPublication:
    def __init__(self, root: Path, job_id: str, version: int, storage: ObjectStorage):
        self.root, self.storage = root, storage
        self.journal = {"operation_id": uuid.uuid4().hex, "job_id": job_id, "version": version}
        self.directory, self.zip_path, self.key = _paths(root, self.journal)
        if self.directory.exists() or self.zip_path.exists() or storage.exists(self.key):
            raise ValueError("Export destination already exists. Resolve it before retrying.")
        self.stage = root / (".nature-export-" + self.journal["operation_id"])
        self.stage.mkdir()
        try:
            write_json(self.stage / MARKER, self.journal)
            self.package = self.stage / "package"
            self.package.mkdir()
        except BaseException:
            shutil.rmtree(self.stage)
            raise
        self.staged_zip = self.stage / "bundle.zip"

    def publish(self) -> str:
        digest = sha256_file(self.staged_zip)
        validate_package(self.package, self.staged_zip, digest)
        self.journal["zip_sha256"] = digest
        write_json(self.stage / MARKER, self.journal)
        write_json(self.package / MARKER, self.journal)
        self.package.replace(self.directory)
        self.staged_zip.replace(self.zip_path)
        self.storage.put_file(self.zip_path, self.key, content_type="application/zip")
        if storage_sha256(self.storage, self.key) != digest:
            raise ValueError("Stored export ZIP checksum does not match.")
        return digest


def _reconcile_stage(db: Session, root: Path, stage: Path, storage: ObjectStorage) -> None:
    journal = json.loads((stage / MARKER).read_text(encoding="utf-8"))
    if stage.name != ".nature-export-" + journal["operation_id"] or not re.fullmatch(
        r"[0-9a-f]{32}", journal["operation_id"]
    ):
        raise ValueError("Invalid export operation journal.")
    directory, zip_path, key = _paths(root, journal)
    bundle = db.query(ExportBundle).filter_by(job_id=journal["job_id"], version=journal["version"]).first()
    committed = bundle and (bundle.manifest_json or {}).get("operation_id") == journal["operation_id"]
    marker = directory / MARKER
    owned = marker.is_file() and json.loads(marker.read_text(encoding="utf-8")).get("operation_id") == journal["operation_id"]
    if committed:
        # The database is authoritative only after commit. Verify before removing the journal.
        verify_bundle(bundle, storage)
        if owned:
            marker.unlink()
    else:
        digest = journal.get("zip_sha256")
        if owned:
            shutil.rmtree(directory)
        if digest and zip_path.is_file() and sha256_file(zip_path) == digest:
            zip_path.unlink()
        if digest and storage.exists(key) and storage_sha256(storage, key) == digest:
            storage.delete(key)
    shutil.rmtree(stage)


def verify_bundle(bundle: ExportBundle, storage: ObjectStorage) -> None:
    directory = Path(bundle.local_export_dir)
    manifest = validate_package(directory, directory.parent / (directory.name + ".zip"), bundle.sha256)
    if manifest != bundle.manifest_json or storage_sha256(storage, bundle.zip_storage_key) != bundle.sha256:
        raise ValueError("Export manifest or stored ZIP does not match the database.")


@contextmanager
def export_lock(db: Session):
    lease = FileLease(lock_directory(db) / "exports.lock")
    if not lease.acquire(timeout=10):
        raise TimeoutError("Another export or recovery is in progress.")
    try:
        yield
    finally:
        lease.release()


@contextmanager
def publication_scope(db: Session, settings: Settings, storage: ObjectStorage, job_id: str, version: int):
    with export_lock(db):
        root = settings.resolve_path(settings.exports_dir)
        root.mkdir(parents=True, exist_ok=True)
        publication = ExportPublication(root, job_id, version, storage)
        try:
            yield publication
        except BaseException:
            db.rollback()
            _reconcile_stage(db, root, publication.stage, storage)
            raise
        else:
            _reconcile_stage(db, root, publication.stage, storage)


def recover_exports(db: Session, settings: Settings, storage: ObjectStorage) -> list[str]:
    """Reconcile interrupted publications and mark damaged committed exports invalid."""
    problems = []
    with export_lock(db):
        root = settings.resolve_path(settings.exports_dir)
        if root.is_dir():
            for stage in root.glob(".nature-export-*"):
                if not stage.is_dir() or stage.is_symlink():
                    continue
                if not (stage / MARKER).is_file():
                    # A crash can occur between mkdir and the first journal rename.
                    # Only remove an empty directory or its known temporary journal.
                    if re.fullmatch(r"\.nature-export-[0-9a-f]{32}", stage.name):
                        entries = list(stage.iterdir())
                        if all(p.name == ".nature-export.tmp" and p.is_file() for p in entries):
                            try:
                                shutil.rmtree(stage)
                            except OSError as exc:
                                problems.append(f"Export journal {stage.name}: {exc}")
                    continue
                try:
                    _reconcile_stage(db, root, stage, storage)
                except Exception as exc:
                    problems.append(f"Export journal {stage.name}: {exc}")
        for bundle in db.query(ExportBundle).filter_by(integrity_status="verified").all():
            try:
                verify_bundle(bundle, storage)
            except Exception as exc:
                bundle.integrity_status = "invalid"
                job = db.get(ProductionJob, bundle.job_id)
                if job and job.export_bundle_id == bundle.id:
                    job.status = "failed"
                    job.last_error = f"Export integrity check failed: {exc}"
                db.add(AuditEvent(job_id=bundle.job_id, actor="system", event_type="export_integrity_failed",
                                  message=f"Export {bundle.id} failed verification.",
                                  payload_json={"export_bundle_id": bundle.id}))
                problems.append(f"Export {bundle.id}: {exc}")
        db.commit()
    return problems
