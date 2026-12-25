"""Platform-ready export packager (Instagram Reels, YouTube Shorts, TikTok) — NO auto-publishing."""
from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings, StudioYamlConfig
from app.db.models import ApprovalDecision, ExportBundle, ProductionJob, QualityInspection, SourceAsset, VideoGeneration
from app.media.ffmpeg_ops import probe_video
from app.media.image_ops import sha256_file
from app.orchestrator.export_integrity import COVER, MANIFEST, VIDEO, ExportPublication
from app.services.media_integrity import reviewed_video_hash, storage_sha256
from app.storage.base import ObjectStorage


def build_export_bundle(
    db: Session,
    job: ProductionJob,
    source_asset: SourceAsset,
    vg: VideoGeneration,
    qa: QualityInspection | None,
    settings: Settings,
    studio_cfg: StudioYamlConfig,
    storage: ObjectStorage,
    publication: ExportPublication,
    approval: ApprovalDecision,
    idempotency_key: str | None,
) -> ExportBundle:
    """Create a verified, self-contained export directory & ZIP bundle for manual publishing."""
    if not vg.normalized_storage_key:
        raise ValueError("Cannot export job without a normalized MP4.")

    digest = reviewed_video_hash(storage, job, vg, qa)
    if (approval.job_id != job.id or approval.decision != "approved"
            or approval.video_generation_id != vg.id or approval.quality_inspection_id != qa.id
            or approval.video_sha256 != digest):
        raise ValueError("Approval does not match this video and quality inspection.")
    if source_asset.id != job.source_asset_id or storage_sha256(storage, source_asset.storage_key) != source_asset.sha256:
        raise ValueError("Source photograph is missing, changed or belongs to another job.")
    version = publication.journal["version"]
    export_root = publication.package
    estimated_size = int((vg.ffprobe_json or {}).get("size_bytes") or 0)
    if shutil.disk_usage(export_root).free < estimated_size * 4 + 1024 * 1024:
        raise OSError("Insufficient disk space for the export package.")
    video_dest = export_root / VIDEO
    storage.get_to_path(vg.normalized_storage_key, video_dest)
    if sha256_file(video_dest) != digest:
        raise ValueError("Export video changed while copying.")
    info = probe_video(video_dest)
    spec = studio_cfg.video_spec
    if (not info["has_video"] or (info["width"], info["height"]) != (spec.width, spec.height)
            or not spec.min_duration_sec <= info["duration_sec"] <= spec.max_duration_sec
            or abs(info["fps"] - spec.fps) > 0.1):
        raise ValueError("Export video does not match the configured video specification.")
    if not vg.thumbnail_storage_key:
        raise ValueError("Export cover reference is missing.")
    thumb_dest = export_root / COVER
    cover_digest = storage_sha256(storage, vg.thumbnail_storage_key)
    storage.get_to_path(vg.thumbnail_storage_key, thumb_dest)
    if sha256_file(thumb_dest) != cover_digest:
        raise ValueError("Export cover changed while copying.")

    video_sha = sha256_file(video_dest)
    platforms = studio_cfg.schedule.target_platforms

    # Minimalist metadata — zero on-screen text/captions inside the video itself
    attribution = f"\n{source_asset.attribution_text}" if (source_asset.attribution_required and source_asset.attribution_text) else ""
    cat = studio_cfg.get_category(job.category)
    cat_label = cat.label if cat else job.category.replace("_", " ").title()
    tag_slug = job.category.replace("_", "")

    manifest: dict[str, Any] = {
        "operation_id": publication.journal["operation_id"],
        "job_id": job.id,
        "export_version": version,
        "title": job.title,
        "category": job.category,
        "category_label": cat_label,
        "auto_published": False,
        "publish_mode": "manual_export_only",
        "scheduled_post_for": job.scheduled_post_for.isoformat() if job.scheduled_post_for else None,
        "timezone": studio_cfg.schedule.timezone,
        "video": {
            "filename": video_dest.name,
            "sha256": video_sha,
            "width": vg.width,
            "height": vg.height,
            "fps": vg.fps,
            "duration_sec": vg.duration_sec,
            "has_audio": vg.has_audio,
            "provider": vg.provider,
            "is_synthetic_test_fixture": vg.is_synthetic_test_fixture,
        },
        "cover": {"filename": COVER, "sha256": sha256_file(thumb_dest)},
        "approval": {"id": approval.id, "video_generation_id": vg.id, "quality_inspection_id": qa.id,
                     "video_sha256": digest},
        "source_provenance": {
            "source_asset_id": source_asset.id,
            "origin": source_asset.origin,
            "source_url": source_asset.source_url,
            "photographer": source_asset.photographer,
            "license_name": source_asset.license_name,
            "license_url": source_asset.license_url,
            "attribution_required": source_asset.attribution_required,
            "attribution_text": source_asset.attribution_text,
            "is_ai_generated_source_photo": source_asset.is_ai_generated,
            "is_synthetic_test_fixture": source_asset.is_synthetic_test_fixture,
            "authenticity_verified": source_asset.authenticity_verified,
            "authenticity_disclaimer": (
                "SYNTHETIC DRY-RUN TEST FIXTURE — DO NOT PUBLISH."
                if (source_asset.is_synthetic_test_fixture or vg.is_synthetic_test_fixture)
                else "Video animated from real source photograph with locked-camera constraints."
            ),
        },
        "quality_inspection": {
            "passed": qa.passed if qa else None,
            "overall_score": qa.overall_score if qa else None,
            "inspector_backend": qa.inspector_backend if qa else None,
        },
        "platform_packages": {
            "instagram_reels": {
                "caption": f"{job.title}.{attribution}",
                "hashtags": ["#nature", "#minimalnature", "#peacefulnature", f"#{tag_slug}", "#calm"],
            },
            "youtube_shorts": {
                "title": f"{job.title} | Peaceful Nature #Shorts",
                "description": f"{cat_label} — stationary ambient nature footage.{attribution}",
            },
            "tiktok": {
                "caption": f"{job.title}. #nature #peaceful #{tag_slug} #ambient{attribution}",
            },
        },
    }

    manifest_path = export_root / MANIFEST
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Create ZIP bundle in object storage
    zip_path = publication.staged_zip
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(video_dest, arcname=video_dest.name)
        zf.write(manifest_path, arcname=manifest_path.name)
        zf.write(thumb_dest, arcname=thumb_dest.name)

    zip_sha = publication.publish()

    bundle = ExportBundle(
        job_id=job.id,
        video_generation_id=vg.id,
        approval_id=approval.id,
        video_sha256=digest,
        idempotency_key=idempotency_key,
        integrity_status="verified",
        version=version,
        zip_storage_key=publication.key,
        local_export_dir=str(publication.directory),
        platforms=platforms,
        manifest_json=manifest,
        sha256=zip_sha,
    )
    db.add(bundle)
    db.flush()
    return bundle
