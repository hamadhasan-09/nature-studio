"""Read desktop data and decode previews away from the Qt GUI thread."""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageReader

from app.db.models import (
    AmbientAudioAsset, AuditEvent, ExportBundle, MotionPlanRecord, ProductionJob,
    QualityInspection, SourceAsset, StageRun,
)
from app.db.session import get_session_factory
from app.services.flow_handoff import latest_handoff
from app.services.schedule_service import compute_schedule_status
from app.storage import get_storage
from app.storage.local import LocalObjectStorage


@dataclass
class DesktopSnapshot:
    jobs: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    exports: list = field(default_factory=list)
    audio: list = field(default_factory=list)
    audit: list = field(default_factory=list)
    qa: dict = field(default_factory=dict)
    job_id: str | None = None
    source_id: str | None = None
    plan: MotionPlanRecord | None = None
    runs: list = field(default_factory=list)
    handoff: dict | None = None
    job_preview: QImage = field(default_factory=QImage)
    source_preview: QImage = field(default_factory=QImage)
    schedule: dict = field(default_factory=dict)


def _preview(key: str | None, size: QSize) -> QImage:
    storage = get_storage()
    if not key or not isinstance(storage, LocalObjectStorage):
        return QImage()
    path = storage.resolve_local_path(key)
    if not path.is_file():
        return QImage()
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    original = reader.size()
    if original.isValid():
        reader.setScaledSize(original.scaled(size, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


def read_desktop_snapshot(job_id: str | None, source_id: str | None) -> DesktopSnapshot:
    with get_session_factory()() as db:
        snap = DesktopSnapshot(job_id=job_id, source_id=source_id)
        snap.jobs = db.query(ProductionJob).order_by(ProductionJob.created_at.desc()).all()
        snap.sources = db.query(SourceAsset).order_by(SourceAsset.created_at.desc()).all()
        snap.exports = db.query(ExportBundle).order_by(ExportBundle.created_at.desc()).all()
        snap.audio = db.query(AmbientAudioAsset).order_by(AmbientAudioAsset.created_at.desc()).all()
        snap.audit = db.query(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(100).all()
        for qa in db.query(QualityInspection).order_by(QualityInspection.created_at.desc()).all():
            snap.qa.setdefault(qa.job_id, qa)
        job = next((j for j in snap.jobs if j.id == job_id), None)
        if job:
            snap.plan = db.query(MotionPlanRecord).filter_by(job_id=job.id).order_by(
                MotionPlanRecord.version.desc()).first()
            snap.runs = db.query(StageRun).filter_by(job_id=job.id).order_by(StageRun.started_at.asc()).all()
            _, snap.handoff = latest_handoff(db, job.id)
        asset = next((a for a in snap.sources if job and a.id == job.source_asset_id), None)
        selected = next((a for a in snap.sources if a.id == source_id), None)
    if job:
        key = job.thumbnail_storage_key or (asset.cropped_storage_key or asset.storage_key if asset else None)
        snap.job_preview = _preview(key, QSize(200, 290))
    if selected:
        snap.source_preview = _preview(selected.cropped_storage_key or selected.storage_key, QSize(240, 360))
    snap.schedule = compute_schedule_status()
    return snap
