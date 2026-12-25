"""Platform-ready export packager (Instagram Reels, YouTube Shorts, TikTok) — NO auto-publishing."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings, StudioYamlConfig
from app.db.models import ExportBundle, ProductionJob, QualityInspection, SourceAsset, VideoGeneration
from app.media.image_ops import sha256_file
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
) -> ExportBundle:
    """Create a verified, self-contained export directory & ZIP bundle for manual publishing."""
    if not vg.normalized_storage_key:
        raise ValueError("Cannot export job without a normalized MP4.")

    prior_count = db.query(ExportBundle).filter_by(job_id=job.id).count()
    version = prior_count + 1
    export_root = settings.resolve_path(settings.exports_dir) / f"{job.id}_v{version}"
    export_root.mkdir(parents=True, exist_ok=True)

    video_dest = export_root / "video_9x16_1080x1920.mp4"
    storage.get_to_path(vg.normalized_storage_key, video_dest)

    thumb_dest: Path | None = None
    if vg.thumbnail_storage_key and storage.exists(vg.thumbnail_storage_key):
        thumb_dest = export_root / "cover.jpg"
        storage.get_to_path(vg.thumbnail_storage_key, thumb_dest)

    video_sha = sha256_file(video_dest)
    platforms = studio_cfg.schedule.target_platforms

    # Minimalist metadata — zero on-screen text/captions inside the video itself
    attribution = f"\n{source_asset.attribution_text}" if (source_asset.attribution_required and source_asset.attribution_text) else ""
    cat = studio_cfg.get_category(job.category)
    cat_label = cat.label if cat else job.category.replace("_", " ").title()
    tag_slug = job.category.replace("_", "")

    manifest: dict[str, Any] = {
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

    manifest_path = export_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Create ZIP bundle in object storage
    zip_path = export_root.parent / f"{job.id}_v{version}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(video_dest, arcname=video_dest.name)
        zf.write(manifest_path, arcname=manifest_path.name)
        if thumb_dest and thumb_dest.exists():
            zf.write(thumb_dest, arcname=thumb_dest.name)

    zip_sha = sha256_file(zip_path)
    zip_key = f"exports/{job.id}/bundle_v{version}.zip"
    storage.put_file(zip_path, zip_key, content_type="application/zip")

    bundle = ExportBundle(
        job_id=job.id,
        version=version,
        zip_storage_key=zip_key,
        local_export_dir=str(export_root),
        platforms=platforms,
        manifest_json=manifest,
        sha256=zip_sha,
    )
    db.add(bundle)
    db.flush()
    return bundle
