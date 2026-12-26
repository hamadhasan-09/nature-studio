"""Read desktop data and decode previews away from the Qt GUI thread."""
from __future__ import annotations

from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
from app.config import get_settings
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QImageReader

from app.db.models import (
    AmbientAudioAsset, AuditEvent, ExportBundle, MotionPlanRecord, PhotoRecommendation,
    ProductionJob, ProductionProject, ProjectPhotoSelection, QualityInspection, SourceAsset, StageRun,
    VideoGeneration, SoundResearchRun, FinalEditRecord, FinalVideoVariant, FinalVideoApproval,
    SoundRecommendation,
)
from app.db.session import get_session_factory
from app.services.flow_handoff import latest_handoff
from app.services.publishing import PublishingPerformanceAgent
from app.services.schedule_service import compute_schedule_status
from app.storage import get_storage
from app.storage.local import LocalObjectStorage


@dataclass
class DesktopSnapshot:
    projects: list = field(default_factory=list)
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
    project_photos: list = field(default_factory=list)
    project_photo_previews: dict = field(default_factory=dict)
    project_photo_jobs: dict = field(default_factory=dict)
    project_photo_plans: dict = field(default_factory=dict)
    project_photo_videos: dict = field(default_factory=dict)
    project_photo_handoffs: dict = field(default_factory=dict)
    project_video_previews: dict = field(default_factory=dict)
    project_photo_sound_runs: dict = field(default_factory=dict)
    project_photo_final_edits: dict = field(default_factory=dict)
    project_final_previews: dict = field(default_factory=dict)
    publishing_accounts: list = field(default_factory=list)
    publishing_variants: list = field(default_factory=list)
    publishing_queue: list = field(default_factory=list)
    publishing_performance: dict = field(default_factory=dict)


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


def read_desktop_snapshot(job_id: str | None, source_id: str | None, project_id: str | None = None) -> DesktopSnapshot:
    with get_session_factory()() as db:
        snap = DesktopSnapshot(job_id=job_id, source_id=source_id)
        snap.projects = db.query(ProductionProject).order_by(ProductionProject.created_at.desc()).all()
        snap.jobs = db.query(ProductionJob).order_by(ProductionJob.created_at.desc()).all()
        snap.sources = db.query(SourceAsset).order_by(SourceAsset.created_at.desc()).all()
        snap.exports = db.query(ExportBundle).order_by(ExportBundle.created_at.desc()).all()
        snap.audio = db.query(AmbientAudioAsset).order_by(AmbientAudioAsset.created_at.desc()).all()
        snap.audit = db.query(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(100).all()
        publishing_agent = PublishingPerformanceAgent(get_settings(), get_storage())
        snap.publishing_accounts = publishing_agent.accounts(db)
        snap.publishing_variants = publishing_agent.eligible_variants(db)
        snap.publishing_queue = publishing_agent.queue(db)
        snap.publishing_performance = publishing_agent.performance(db)
        for qa in db.query(QualityInspection).order_by(QualityInspection.created_at.desc()).all():
            snap.qa.setdefault(qa.job_id, qa)
        job = next((j for j in snap.jobs if j.id == job_id), None)
        selected_project_id = project_id or (job.project_id if job else None)
        if selected_project_id:
            snap.project_photos = db.query(ProjectPhotoSelection).filter_by(project_id=selected_project_id).order_by(
                ProjectPhotoSelection.created_at.asc(), ProjectPhotoSelection.id.asc()
            ).all()
            for selection in snap.project_photos:
                _ = selection.source_asset
                _ = selection.recommendation
                asset = selection.source_asset
                thumbnail_key = (asset.metadata_json or {}).get("thumbnail_storage_key") or asset.cropped_storage_key
                snap.project_photo_previews[asset.id] = _preview(thumbnail_key, QSize(56, 76))
                photo_job = next((item for item in snap.jobs if item.project_id == selected_project_id
                                  and item.source_asset_id == asset.id), None)
                if not photo_job:
                    continue
                snap.project_photo_jobs[asset.id] = photo_job
                plan = db.query(MotionPlanRecord).filter_by(job_id=photo_job.id).order_by(
                    MotionPlanRecord.version.desc()).first()
                if plan:
                    snap.project_photo_plans[asset.id] = plan
                completed_video = db.query(VideoGeneration).filter_by(
                    job_id=photo_job.id, status="completed"
                ).filter(VideoGeneration.normalized_storage_key.is_not(None)).order_by(
                    VideoGeneration.created_at.desc(), VideoGeneration.id.desc()).first()
                video = completed_video or db.query(VideoGeneration).filter_by(job_id=photo_job.id).order_by(
                    VideoGeneration.created_at.desc(), VideoGeneration.id.desc()).first()
                if video:
                    snap.project_photo_videos[asset.id] = video
                    if video.thumbnail_storage_key:
                        snap.project_video_previews[asset.id] = _preview(
                            video.thumbnail_storage_key, QSize(92, 124)
                        )
                    _, handoff = latest_handoff(db, photo_job.id)
                    if handoff:
                        snap.project_photo_handoffs[asset.id] = handoff
                    sound_run = db.query(SoundResearchRun).filter_by(
                        job_id=photo_job.id, video_generation_id=video.id
                    ).order_by(SoundResearchRun.created_at.desc(), SoundResearchRun.id.desc()).first()
                    if sound_run:
                        _ = sound_run.recommendations
                        snap.project_photo_sound_runs[asset.id] = sound_run
                    if video.status == "completed":
                        final_edit = db.query(FinalEditRecord).filter_by(
                            job_id=photo_job.id, video_generation_id=video.id
                        ).order_by(FinalEditRecord.created_at.desc(), FinalEditRecord.id.desc()).first()
                        if final_edit:
                            variant_rows = []
                            variants = db.query(FinalVideoVariant).filter_by(final_edit_id=final_edit.id).order_by(
                                FinalVideoVariant.platform.asc()
                            ).all()
                            for variant in variants:
                                sound = db.get(SoundRecommendation, variant.sound_recommendation_id)
                                approval = db.query(FinalVideoApproval).filter_by(
                                    final_video_variant_id=variant.id
                                ).first()
                                variant_rows.append({
                                    "id": variant.id,
                                    "platform": variant.platform,
                                    "status": variant.status,
                                    "sound_name": sound.sound_name if sound else "Unknown sound",
                                    "sound_creator": sound.creator if sound else "Unknown creator",
                                    "sound_recommendation_id": variant.sound_recommendation_id,
                                    "source_url": sound.original_source_url if sound else None,
                                    "license_name": sound.license_name if sound else "Unknown license",
                                    "license_url": sound.license_url if sound else None,
                                    "attribution_required": bool(sound.attribution_required) if sound else False,
                                    "attribution_text": sound.attribution_text if sound else None,
                                    "usage_restrictions": sound.usage_restrictions if sound else "Unavailable",
                                    "final_video_storage_key": variant.final_video_storage_key,
                                    "thumbnail_storage_key": variant.thumbnail_storage_key,
                                    "final_video_sha256": variant.final_video_sha256,
                                    "duration_sec": variant.duration_sec,
                                    "width": variant.width,
                                    "height": variant.height,
                                    "fps": variant.fps,
                                    "selection_reason": variant.selection_reason,
                                    "rights_basis": variant.rights_basis,
                                    "rights_attestation": variant.rights_attestation,
                                    "legal_platforms": variant.legal_platforms or [],
                                    "video_quality_report": variant.video_quality_report_json or {},
                                    "audio_quality_report": variant.audio_quality_report_json or {},
                                    "approval": ({"decision": approval.decision,
                                                  "checksum": approval.final_video_sha256,
                                                  "reviewer": approval.reviewer} if approval else None),
                                })
                                preview = _preview(variant.thumbnail_storage_key, QSize(92, 124))
                                if not preview.isNull():
                                    snap.project_final_previews[variant.id] = preview
                            snap.project_photo_final_edits[asset.id] = {
                                "id": final_edit.id,
                                "status": final_edit.status,
                                "summary": final_edit.summary,
                                "input": final_edit.input_json or {},
                                "variants": variant_rows,
                            }
        if job:
            snap.plan = db.query(MotionPlanRecord).filter_by(job_id=job.id).order_by(
                MotionPlanRecord.version.desc()).first()
            snap.runs = db.query(StageRun).filter_by(job_id=job.id).order_by(StageRun.started_at.asc()).all()
            _, snap.handoff = latest_handoff(db, job.id)
        asset = next((a for a in snap.sources if job and a.id == job.source_asset_id), None)
        selected = next((a for a in snap.sources if a.id == source_id), None)
    if job:
        asset_thumb = (asset.metadata_json or {}).get("thumbnail_storage_key") if asset else None
        key = job.thumbnail_storage_key or asset_thumb or (asset.cropped_storage_key or asset.storage_key if asset else None)
        snap.job_preview = _preview(key, QSize(200, 290))
    if selected:
        metadata = selected.metadata_json or {}
        key = metadata.get("thumbnail_storage_key") or selected.cropped_storage_key or selected.storage_key
        snap.source_preview = _preview(key, QSize(240, 360))
    snap.schedule = compute_schedule_status()
    return snap


def read_photo_recommendations(category: str | None = None, origins: list[str] | None = None) -> list[dict]:
    """Load ranked candidates and decode thumbnails away from the GUI thread."""
    with get_session_factory()() as db:
        query = db.query(PhotoRecommendation)
        if category:
            query = query.filter_by(category=category)
        if origins:
            query = query.filter(PhotoRecommendation.origin.in_(origins))
        rows = query.order_by(PhotoRecommendation.overall_score.desc(), PhotoRecommendation.created_at.desc()).limit(250).all()
        result = []
        storage = get_storage()
        remote_rows = [row for row in rows if not row.source_asset and row.preview_url]
        remote_images: dict[str, QImage] = {}

        def fetch_preview(row: PhotoRecommendation) -> tuple[str, QImage]:
            try:
                response = httpx.get(row.preview_url, timeout=8.0, follow_redirects=True)
                response.raise_for_status()
                image = QImage.fromData(response.content)
                if not image.isNull():
                    image = image.scaled(92, 124, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
                return row.id, image
            except Exception:
                return row.id, QImage()

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(fetch_preview, row) for row in remote_rows]
            for future in as_completed(futures):
                rec_id, image = future.result()
                remote_images[rec_id] = image
        for row in rows:
            thumbnail = QImage()
            if row.source_asset:
                metadata = row.source_asset.metadata_json or {}
                key = metadata.get("thumbnail_storage_key") or row.source_asset.cropped_storage_key
                thumbnail = _preview(key, QSize(92, 124))
            if thumbnail.isNull():
                thumbnail = remote_images.get(row.id, QImage())
            creator_url = row.creator_url
            if row.origin == "unsplash" and creator_url:
                creator_url += ("&" if "?" in creator_url else "?") + "utm_source=nature_studio&utm_medium=referral"
            result.append({
                "id": row.id,
                "source_asset_id": row.source_asset_id,
                "title": row.title,
                "origin": row.origin,
                "photographer": row.photographer or "Unknown creator",
                "creator_url": creator_url,
                "source_url": row.source_url,
                "license_name": row.license_name,
                "license_url": row.license_url,
                "attribution_required": row.attribution_required,
                "attribution_text": row.attribution_text,
                "width": row.width,
                "height": row.height,
                "score": row.overall_score,
                "analysis": row.analysis_json or {},
                "explanation": row.explanation,
                "preview_url": row.preview_url or (storage.get_url(key) if row.source_asset and key else None),
                "thumbnail": thumbnail,
            })
        return result
