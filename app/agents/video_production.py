"""Agent 3: Video Production Agent — calls pluggable video provider + deterministic FFmpeg normalization."""
from __future__ import annotations

import tempfile
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import Settings, StudioYamlConfig
from app.db.base import utcnow
from app.db.models import AmbientAudioAsset, MotionPlanRecord, ProductionJob, SourceAsset, VideoGeneration
from app.media.ffmpeg_ops import extract_thumbnail, normalize_video_to_spec
from app.providers.video import build_video_provider
from app.providers.video.manual import GoogleFlowManualProvider
from app.schemas.agents import MotionPlan, VideoGenerationOutput
from app.services.flow_handoff import file_sha256, latest_handoff, prepare_handoff, validate_flow_video, verify_handoff
from app.media.image_ops import sha256_file
from app.storage.base import ObjectStorage


class VideoProductionAgent:
    """Produces a normalized 9:16 1080x1920 30fps MP4 via pluggable provider + deterministic FFmpeg."""

    name = "video_production"

    def __init__(self, settings: Settings, studio_cfg: StudioYamlConfig, storage: ObjectStorage) -> None:
        self.settings = settings
        self.studio_cfg = studio_cfg
        self.storage = storage

    def run(
        self,
        db: Session,
        job: ProductionJob,
        motion_plan: MotionPlan,
        motion_plan_record: MotionPlanRecord,
        cropped_source_key: str,
        ambient_audio: AmbientAudioAsset | None = None,
    ) -> tuple[VideoGeneration, VideoGenerationOutput]:
        provider = build_video_provider(job.video_provider, self.settings)
        handoff = None
        flow_import = None
        source_path = None
        clip_path = None
        if isinstance(provider, GoogleFlowManualProvider):
            asset = db.get(SourceAsset, job.source_asset_id) if job.source_asset_id else None
            if not asset:
                raise ValueError('Google Flow source photograph is missing.')
            prior, metadata = latest_handoff(db, job.id)
            handoff = prepare_handoff(
                self.settings, self.storage, job, asset, motion_plan_record, motion_plan, db=db
            )
            source_path = verify_handoff(handoff, job.id)
            if (prior and prior.status == 'awaiting_dropin' and metadata
                    and metadata['handoff'].get('motion_plan_id') == motion_plan_record.id):
                flow_import = metadata.get('flow_import')
            if flow_import:
                clip_path = Path(flow_import['path'])
                if flow_import.get('job_id') != job.id or not clip_path.is_file() or file_sha256(clip_path) != flow_import['sha256']:
                    raise ValueError('Flow clip is missing, changed, or belongs to another job.')
                validate_flow_video(clip_path)
        vg = VideoGeneration(
            job_id=job.id,
            source_asset_id=job.source_asset_id,
            motion_plan_id=motion_plan_record.id,
            provider=provider.name,
            status="processing",
        )
        db.add(vg)
        db.flush()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_img = source_path or self.storage.get_to_path(cropped_source_key, tmp_dir / 'source_9x16.jpg')
            options = dict(job_id=job.id, source_image_path=src_img, motion_plan=motion_plan,
                           output_dir=tmp_dir / 'raw', dry_run=job.dry_run)
            if isinstance(provider, GoogleFlowManualProvider):
                result = provider.generate(**options, handoff=handoff, clip_path=clip_path)
                if flow_import:
                    result.response_metadata['flow_import'] = flow_import
            else:
                result = provider.generate(**options)

            vg.external_task_id = result.external_task_id
            vg.provider_response_json = result.response_metadata
            vg.is_synthetic_test_fixture = result.is_synthetic_test_fixture

            if result.status == "awaiting_dropin":
                vg.status = "awaiting_dropin"
                db.commit()
                return vg, VideoGenerationOutput(
                    provider=provider.name,
                    status="awaiting_dropin",
                    video_generation_id=vg.id,
                    notes=str(result.response_metadata.get("instruction", "Waiting for manual clip drop-in.")),
                )

            if result.status == "failed" or result.raw_video_path is None:
                vg.status = "failed"
                vg.error_message = result.error_message or "Video provider failed without raw output."
                vg.finished_at = utcnow()
                db.commit()
                return vg, VideoGenerationOutput(
                    provider=provider.name,
                    status="failed",
                    video_generation_id=vg.id,
                    notes=vg.error_message,
                )

            raw_key = f"videos/raw/{job.id}/{vg.id}.mp4"
            self.storage.put_file(result.raw_video_path, raw_key, content_type="video/mp4")
            vg.raw_storage_key = raw_key

            # Optional real field-recorded ambient audio
            audio_local: Path | None = None
            if ambient_audio is not None and self.storage.exists(ambient_audio.storage_key):
                audio_local = self.storage.get_to_path(
                    ambient_audio.storage_key, tmp_dir / f"ambient_{Path(ambient_audio.storage_key).name}"
                )

            normalized_local = tmp_dir / f"{vg.id}_normalized_9x16.mp4"
            probe_info = normalize_video_to_spec(
                raw_video_path=result.raw_video_path,
                output_path=normalized_local,
                spec=self.studio_cfg.video_spec,
                target_duration_sec=motion_plan.duration_sec,
                ambient_audio_path=audio_local,
            )

            thumb_local = tmp_dir / f"{vg.id}_thumb.jpg"
            extract_thumbnail(normalized_local, thumb_local)

            norm_key = f"videos/normalized/{job.id}/{vg.id}.mp4"
            thumb_key = f"videos/thumbnails/{job.id}/{vg.id}.jpg"
            self.storage.put_file(normalized_local, norm_key, content_type="video/mp4")
            self.storage.put_file(thumb_local, thumb_key, content_type="image/jpeg")

            vg.normalized_storage_key = norm_key
            vg.sha256 = sha256_file(normalized_local)
            vg.thumbnail_storage_key = thumb_key
            vg.duration_sec = probe_info["duration_sec"]
            vg.width = probe_info["width"]
            vg.height = probe_info["height"]
            vg.fps = probe_info["fps"]
            vg.has_audio = probe_info["has_audio"]
            vg.ffprobe_json = probe_info
            vg.status = "completed"
            vg.finished_at = utcnow()
            db.commit()

            notes = (
                "Normalized to exact 1080x1920 30fps MP4 via deterministic FFmpeg."
                + (" [SYNTHETIC STATIC TEST FIXTURE]" if vg.is_synthetic_test_fixture else "")
            )
            return vg, VideoGenerationOutput(
                provider=provider.name,
                status="completed",
                video_generation_id=vg.id,
                external_task_id=vg.external_task_id,
                raw_storage_key=raw_key,
                normalized_storage_key=norm_key,
                thumbnail_storage_key=thumb_key,
                duration_sec=vg.duration_sec,
                width=vg.width,
                height=vg.height,
                fps=vg.fps,
                has_audio=vg.has_audio,
                is_synthetic_test_fixture=vg.is_synthetic_test_fixture,
                ffprobe_summary={
                    "duration_sec": probe_info["duration_sec"],
                    "width": probe_info["width"],
                    "height": probe_info["height"],
                    "fps": probe_info["fps"],
                    "video_codec": probe_info["video_codec"],
                    "pix_fmt": probe_info["pix_fmt"],
                    "has_audio": probe_info["has_audio"],
                },
                notes=notes,
            )
