"""Local, manual-assisted Google Flow handoffs and import coordination."""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import time
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session
from PIL import Image

from app.config import Settings
from app.db.models import (
    AuditEvent, MotionPlanRecord, ProductionJob, ProjectPhotoSelection, SourceAsset, VideoGeneration,
)
from app.media.atomic_files import atomic_output
from app.media.ffmpeg_ops import probe_video
from app.media.tools import find_media_tool
from app.media.image_ops import prepare_vertical_source_image
from app.schemas.agents import MotionPlan
from app.schemas.domain import JobStatus, WorkflowStage
from app.storage.base import ObjectStorage
from app.worker.cancellation import check_cancelled, run_media_process
from app.worker.ownership import FileLease, job_paths, lock_directory, state_guard

FLOW_URL = 'https://flow.google/'
VIDEO_EXTENSIONS = ('.mp4', '.mov', '.mkv', '.webm')


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            check_cancelled()
            digest.update(chunk)
    return digest.hexdigest()


def handoff_root(settings: Settings) -> Path:
    # Keep handoffs beside the configured drop-in folder, including in isolated installs.
    return settings.resolve_path(settings.manual_clips_dir).parent / 'flow'


def _write_json(path: Path, data: dict[str, Any]) -> None:
    with atomic_output(path) as temporary:
        temporary.write_text(json.dumps(data, indent=2), encoding='utf-8')


def verify_handoff(data: dict[str, Any], job_id: str) -> Path:
    if data.get('job_id') != job_id:
        raise ValueError('Handoff belongs to another job.')
    for field, checksum in [('source_path', 'source_sha256'), ('original_path', 'original_sha256')]:
        path = Path(data[field])
        if not path.is_file() or file_sha256(path) != data[checksum]:
            raise ValueError(f'Flow handoff {field} is missing or its checksum changed.')
    return Path(data['source_path'])


def prepare_handoff(settings: Settings, storage: ObjectStorage, job: ProductionJob,
                    asset: SourceAsset, plan_record: MotionPlanRecord, plan: MotionPlan,
                    db: Session | None = None) -> dict[str, Any]:
    selected_for_project = bool(
        db and job.project_id and job.source_asset_id == asset.id and db.query(ProjectPhotoSelection.id).filter_by(
            project_id=job.project_id, source_asset_id=asset.id
        ).first()
    )
    if job.project_id:
        if not selected_for_project or not asset.usage_permitted:
            raise ValueError('Google Flow requires this permitted photograph to be selected in its project.')
        if asset.is_ai_generated or asset.is_synthetic_test_fixture:
            raise ValueError('Google Flow requires a real selected project photograph.')
    else:
        if asset.approval_status != 'approved' or not asset.usage_permitted:
            raise ValueError('Google Flow requires an approved, permitted source photograph.')
        if (asset.is_ai_generated or asset.is_synthetic_test_fixture or not asset.authenticity_verified) and not job.dry_run:
            raise ValueError('Google Flow requires a verified real photograph.')
    directory = handoff_root(settings) / job.id
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / 'handoff.json'
    if manifest.exists():
        previous = json.loads(manifest.read_text(encoding='utf-8'))
        if previous.get('motion_plan_id') == plan_record.id and previous.get('source_asset_id') == asset.id:
            verify_handoff(previous, job.id)
            return previous

    original = directory / ('o-' + asset.sha256[:12] + Path(asset.storage_key).suffix.lower())
    source = directory / ('s-' + asset.sha256[:12] + '.jpg')
    with atomic_output(original) as temporary:
        storage.get_to_path(asset.storage_key, temporary)
        if file_sha256(temporary) != asset.sha256:
            raise ValueError('Original source photograph checksum does not match the database.')
    with atomic_output(source) as temporary:
        if asset.cropped_storage_key:
            storage.get_to_path(asset.cropped_storage_key, temporary)
        else:
            prepare_vertical_source_image(original, temporary)
        with Image.open(temporary) as image:
            if abs(image.width / image.height - 9 / 16) > 0.005:
                raise ValueError('Approved Flow source must be vertical 9:16.')
            image.load()
            if image.format != 'JPEG':
                encoded = io.BytesIO()
                image.convert('RGB').save(encoded, format='JPEG', quality=95)
            else:
                encoded = None
        if encoded is not None:
            temporary.write_bytes(encoded.getvalue())
        source_hash = file_sha256(temporary)
    data = {
        'version': 2, 'job_id': job.id, 'project_id': job.project_id,
        'source_asset_id': asset.id, 'motion_plan_id': plan_record.id,
        'created_ns': time.time_ns(), 'original_path': str(original), 'original_sha256': asset.sha256,
        'source_path': str(source), 'source_sha256': source_hash, 'flow_url': FLOW_URL,
        'expected_path': str(settings.resolve_path(settings.manual_clips_dir) / f'{job.id}.mp4'),
        'prompt_text': plan.prompt_text, 'negative_prompt_text': plan.negative_prompt_text,
        'duration_sec': plan.duration_sec, 'uses_unofficial_api': False, 'paid_api_called': False,
    }
    _write_json(manifest, data)
    return data


def latest_handoff(db: Session, job_id: str) -> tuple[VideoGeneration | None, dict[str, Any] | None]:
    records = db.query(VideoGeneration).filter_by(job_id=job_id, provider='google_flow').order_by(
        VideoGeneration.created_at.desc(), VideoGeneration.id.desc()).all()
    for record in records:
        metadata = record.provider_response_json or {}
        if metadata.get('handoff'):
            return record, metadata
    return None, None


def queue_flow_clip(db: Session, settings: Settings, job_id: str, path: Path, *, automatic: bool = False,
                    received_upload: bool = False) -> str:
    """Snapshot a completed download and queue it for the existing video stage."""
    path = path.resolve()
    if path.suffix.lower() not in VIDEO_EXTENSIONS or not path.is_file():
        raise ValueError('Select an existing supported video file.')
    if automatic and path.stem != job_id:
        raise ValueError('Automatic import requires the exact production job ID as filename.')
    _, guard_path, _ = job_paths(db, job_id)
    with state_guard(guard_path):
        run_path, _, _ = job_paths(db, job_id)
        lease = FileLease(run_path)
        if not lease.acquire():
            raise ValueError('This job is currently being processed.')
        imports = FileLease(lock_directory(db) / 'flow-import.lock')
        try:
            if not imports.acquire(timeout=10):
                raise TimeoutError('Another Flow import is in progress.')
            job = db.get(ProductionJob, job_id, populate_existing=True)
            if not job or job.video_provider != 'google_flow':
                raise ValueError('Google Flow job not found.')
            if job.project_id and job.status != JobStatus.AWAITING_DROPIN.value:
                raise ValueError('This project photo is not waiting for its first Flow download.')
            if job.status not in (JobStatus.AWAITING_DROPIN.value, JobStatus.FAILED.value,
                                  JobStatus.AWAITING_APPROVAL.value):
                raise ValueError('Job is not ready for a Flow clip.')
            if job.current_stage not in (WorkflowStage.VIDEO_GENERATION.value, WorkflowStage.HUMAN_APPROVAL.value):
                raise ValueError('Job is not at the video handoff or review stage.')
            named_job = db.get(ProductionJob, path.stem)
            if named_job and named_job.id != job_id:
                raise ValueError('The selected filename belongs to a different production job.')
            record, metadata = latest_handoff(db, job_id)
            if not record or not metadata:
                # Upgrade an awaiting handoff created by an earlier application version.
                from app.storage import get_storage
                record = db.query(VideoGeneration).filter_by(job_id=job_id, provider='google_flow').order_by(
                    VideoGeneration.created_at.desc()).first()
                plan = db.query(MotionPlanRecord).filter_by(job_id=job_id).order_by(MotionPlanRecord.version.desc()).first()
                asset = db.get(SourceAsset, job.source_asset_id) if job.source_asset_id else None
                if record and plan and asset:
                    handoff = prepare_handoff(
                        settings, get_storage(), job, asset, plan,
                        MotionPlan.model_validate(plan.plan_json), db=db,
                    )
                    metadata = dict(record.provider_response_json or {}, handoff=handoff)
                    record.provider_response_json = metadata
            if not record or not metadata:
                raise ValueError('Prepare a Flow handoff before importing a clip.')
            handoff = metadata['handoff']
            plan = db.query(MotionPlanRecord).filter_by(job_id=job_id).order_by(MotionPlanRecord.version.desc()).first()
            if not plan or handoff.get('motion_plan_id') != plan.id or handoff.get('source_asset_id') != job.source_asset_id:
                raise ValueError('This handoff is out of date. Prepare a new one first.')
            verify_handoff(handoff, job_id)
            before = path.stat()
            if before.st_mtime_ns < handoff['created_ns']:
                raise ValueError('Clip predates this handoff. Select the new download.')
            if not received_upload and time.time_ns() - before.st_mtime_ns < 3_000_000_000:
                raise ValueError('Clip may still be downloading. Wait a few seconds and try again.')
            video_info = validate_flow_video(path)
            digest = file_sha256(path)
            for event in db.query(AuditEvent).filter_by(event_type='flow_clip_queued').all():
                if (event.payload_json or {}).get('sha256') == digest:
                    raise ValueError('This clip has already been imported.')
            dest = Path(handoff['source_path']).parent / f'clip-{digest[:12]}{path.suffix.lower()}'
            with atomic_output(dest) as temporary:
                shutil.copyfile(path, temporary)
                after = path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError('Clip is still being written. Try again after the download finishes.')
                if file_sha256(temporary) != digest:
                    raise ValueError('Clip changed during import.')
            metadata = dict(metadata)
            metadata['flow_import'] = {'job_id': job_id, 'path': str(dest), 'sha256': digest,
                                       'source_name': path.name, 'automatic': automatic,
                                       'probe': video_info}
            db.add(VideoGeneration(job_id=job_id, motion_plan_id=plan.id, provider='google_flow',
                                   source_asset_id=job.source_asset_id, status='awaiting_dropin',
                                   provider_response_json=metadata))
            job.current_stage = WorkflowStage.VIDEO_GENERATION.value
            job.status = JobStatus.PENDING.value
            job.last_error = None
            db.add(AuditEvent(job_id=job_id, actor='flow_monitor' if automatic else 'human',
                              event_type='flow_clip_queued', message=f'Queued {path.name}',
                              payload_json={'sha256': digest, 'automatic': automatic}))
            db.commit()
            return digest
        finally:
            imports.release()
            lease.release()


class FlowDropInMonitor:
    """Only exact job-ID filenames are matched automatically. Other files need selection."""
    def __init__(self, settings: Settings, stable_seconds: float = 3.0):
        self.settings = settings
        self.stable_seconds = stable_seconds
        self._observed: dict[Path, tuple[int, int, float]] = {}

    def scan(self, db: Session, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        folder = self.settings.resolve_path(self.settings.manual_clips_dir)
        if not folder.exists():
            return
        seen = set()
        for job in db.query(ProductionJob).filter_by(video_provider='google_flow',
                                                     status=JobStatus.AWAITING_DROPIN.value).all():
            matches = [folder / f'{job.id}{ext}' for ext in VIDEO_EXTENSIONS
                       if (folder / f'{job.id}{ext}').is_file()]
            if len(matches) != 1:
                continue  # Ambiguous or unnamed downloads require manual selection.
            path = matches[0]
            seen.add(path)
            stat = path.stat()
            old = self._observed.get(path)
            if not old or old[:2] != (stat.st_size, stat.st_mtime_ns):
                self._observed[path] = (stat.st_size, stat.st_mtime_ns, now)
                continue
            if stat.st_size and now - old[2] >= self.stable_seconds:
                try:
                    queue_flow_clip(db, self.settings, job.id, path, automatic=True)
                except (ValueError, OSError, RuntimeError) as exc:
                    db.rollback()
                    db.add(AuditEvent(job_id=job.id, actor='flow_monitor', event_type='flow_clip_rejected',
                                      message=str(exc)))
                    # Avoid repeatedly rejecting the same unchanged file.
                    self._observed[path] = (stat.st_size, stat.st_mtime_ns, float('inf'))
                    db.commit()
        self._observed = {path: value for path, value in self._observed.items() if path in seen}


def validate_flow_video(path: Path) -> dict[str, Any]:
    try:
        info = probe_video(path)
    except (RuntimeError, ValueError, OSError) as exc:
        raise ValueError('Flow clip could not be read by FFprobe.') from exc
    if (not info['has_video'] or not 10.0 <= info['duration_sec'] <= 15.0
            or not 10.0 <= info.get('video_duration_sec', info['duration_sec']) <= 15.0):
        raise ValueError('Flow clip must contain video lasting 10–15 seconds.')
    width, height = info['width'], info['height']
    if width < 720 or height < 1280 or abs(width / height - 9 / 16) > 0.005:
        raise ValueError('Flow clip must be vertical 9:16 at 720×1280 or higher.')
    if not 20 <= info['fps'] <= 60:
        raise ValueError('Flow clip frame rate must be between 20 and 60 fps.')
    ffmpeg = find_media_tool('ffmpeg')
    if not ffmpeg:
        raise RuntimeError('FFmpeg was not found on PATH.')
    result = run_media_process([ffmpeg, '-v', 'error', '-xerror', '-i', str(path),
                                '-map', '0:v:0', '-an', '-f', 'null', '-'], capture_output=True, text=True)
    if result.returncode:
        raise ValueError('Flow clip failed full video decoding: ' + result.stderr[-600:])
    return info
