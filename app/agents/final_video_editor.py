"""Agent 4: rights-aware final video editing, audio/video QA, and checksum approvals."""
from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from app.agents.quality_inspector import QualityInspectorAgent
from app.config import Settings, StudioYamlConfig
from app.db.base import utcnow
from app.db.models import (
    Agent5HandoffRecord, AmbientAudioAsset, AuditEvent, FinalEditRecord, FinalVideoApproval,
    FinalVideoVariant, MotionPlanRecord, ProductionJob, ProductionProject, QualityInspection,
    SoundRecommendation, SoundResearchRun, SourceAsset, VideoGeneration,
)
from app.media.ffmpeg_ops import extract_thumbnail, normalize_video_to_spec, probe_video
from app.media.image_ops import sha256_file
from app.media.tools import find_media_tool
from app.schemas.domain import ApprovalDecisionType, JobStatus
from app.services.media_integrity import storage_sha256
from app.storage.base import ObjectStorage

SUPPORTED_PLATFORMS = ("instagram_reels", "youtube_shorts", "tiktok")
PLATFORM_LABELS = {
    "instagram_reels": "Instagram Reels",
    "youtube_shorts": "YouTube Shorts",
    "tiktok": "TikTok",
}


class FinalVideoEditorAgent:
    """Create independent, platform-scoped final variants without changing Agent 2's video."""

    name = "final_video_editor_agent"

    def __init__(self, settings: Settings, studio_cfg: StudioYamlConfig, storage: ObjectStorage) -> None:
        self.settings = settings
        self.studio_cfg = studio_cfg
        self.storage = storage
        self.quality_inspector = QualityInspectorAgent(settings, studio_cfg, storage)

    def edit_job(
        self,
        db: Session,
        job_id: str,
        *,
        sound_overrides: dict[str, str] | None = None,
        rights_attested_platforms: list[str] | None = None,
        sound_research_run_id: str | None = None,
        force_new: bool = False,
    ) -> FinalEditRecord:
        job = db.get(ProductionJob, job_id)
        if not job or not job.project_id or not job.source_asset_id:
            raise ValueError("Final editing requires a selected photo in a production project.")
        video = db.query(VideoGeneration).filter_by(job_id=job.id, status="completed").filter(
            VideoGeneration.normalized_storage_key.is_not(None)
        ).order_by(VideoGeneration.created_at.desc(), VideoGeneration.id.desc()).first()
        if not video:
            raise ValueError("There is no completed Agent 2 video to edit.")
        video_qa = db.query(QualityInspection).filter_by(job_id=job.id, video_generation_id=video.id).order_by(
            QualityInspection.created_at.desc(), QualityInspection.id.desc()
        ).first()
        if not video_qa or not video_qa.passed:
            raise ValueError("Agent 2's video must pass its visual inspection before final editing.")
        asset = db.get(SourceAsset, job.source_asset_id)
        if not asset or not (asset.cropped_storage_key or asset.storage_key):
            raise ValueError("The original project photograph is unavailable for final inspection.")
        if not self.storage.exists(video.normalized_storage_key):
            raise ValueError("Agent 2's normalized video is missing from storage.")

        sound_run = db.get(SoundResearchRun, sound_research_run_id) if sound_research_run_id else None
        if not sound_run:
            sound_run = db.query(SoundResearchRun).filter_by(job_id=job.id, video_generation_id=video.id).order_by(
                SoundResearchRun.created_at.desc(), SoundResearchRun.id.desc()
            ).first()
        if not sound_run or sound_run.job_id != job.id or sound_run.video_generation_id != video.id:
            raise ValueError("Agent 3 sound recommendations must match this project's generated video.")
        recommendations = db.query(SoundRecommendation).filter_by(run_id=sound_run.id).order_by(
            SoundRecommendation.rank.asc()
        ).all()
        if len(recommendations) != 3:
            raise ValueError("Final editing needs all three Agent 3 sound recommendations.")

        original_digest = storage_sha256(self.storage, video.normalized_storage_key)
        if video.sha256 and original_digest != video.sha256:
            raise ValueError("Agent 2's source video checksum changed; final editing was stopped.")
        project = db.get(ProductionProject, job.project_id)
        motion_plan = db.query(MotionPlanRecord).filter_by(job_id=job.id).order_by(
            MotionPlanRecord.version.desc()
        ).first()
        scene_context = (sound_run.discovery_context_json or {}).get("scene_context") or {}
        platforms = [p for p in _unique_platforms(self.studio_cfg.schedule.target_platforms)
                     if p in SUPPORTED_PLATFORMS]
        overrides = {_normal_platform(key): value for key, value in (sound_overrides or {}).items()}
        attestations = {_normal_platform(value) for value in (rights_attested_platforms or [])}
        if any(platform not in platforms for platform in overrides):
            raise ValueError("Sound override targets a platform outside this project's configured distribution list.")
        allowed_recommendation_ids = {item.id for item in recommendations}
        if not set(overrides.values()).issubset(allowed_recommendation_ids):
            raise ValueError("A sound override must be one of this video's three Agent 3 recommendations.")
        if not force_new:
            previous = db.query(FinalEditRecord).filter_by(
                job_id=job.id, video_generation_id=video.id, sound_research_run_id=sound_run.id
            ).order_by(FinalEditRecord.created_at.desc(), FinalEditRecord.id.desc()).first()
            previous_input = previous.input_json or {} if previous else {}
            if (previous and previous.status in {"awaiting_final_approval", "awaiting_licensed_audio", "ready_for_agent_5"}
                    and previous_input.get("sound_overrides", {}) == overrides
                    and previous_input.get("rights_attested_platforms", []) == sorted(attestations)
                    and previous_input.get("target_platforms", []) == platforms):
                return previous

        edit = FinalEditRecord(
            job_id=job.id, project_id=job.project_id, video_generation_id=video.id,
            sound_research_run_id=sound_run.id, status="processing",
            input_json={
                "agent_2_video_generation_id": video.id,
                "agent_2_video_sha256": original_digest,
                "agent_3_sound_research_run_id": sound_run.id,
                "agent_3_user_selected_recommendation_id": sound_run.selected_recommendation_id,
                "project": {"id": project.id, "title": project.title, "category": project.category} if project else None,
                "source_photo": {"id": asset.id, "title": asset.title, "source_url": asset.source_url,
                                 "creator": asset.photographer, "license_name": asset.license_name,
                                 "license_url": asset.license_url, "sha256": asset.sha256},
                "motion_plan_version": motion_plan.version if motion_plan else None,
                "video_scene_context": scene_context,
                "sound_overrides": overrides,
                "rights_attested_platforms": sorted(attestations),
                "target_platforms": platforms,
                "platform_results": [],
                "automatic_publishing": False,
            },
        )
        db.add(edit)
        db.commit()
        db.refresh(edit)

        results: list[dict[str, Any]] = []
        failed_quality = False
        render_failures: list[str] = []
        created_variants: list[FinalVideoVariant] = []
        for platform in platforms:
            override_id = overrides.get(platform)
            chosen = self._choose_sound(
                recommendations, platform, video.duration_sec or job.target_duration_sec,
                db, override_id=override_id, user_attested=(platform in attestations),
                scene_context=scene_context,
            )
            if isinstance(chosen, dict):
                results.append({"platform": platform, **chosen})
                continue
            recommendation, audio, rights_basis, attestation_text, reason = chosen
            try:
                variant, passed = self._render_variant(
                    db, edit, job, video, asset, recommendation, audio, platform,
                    rights_basis, attestation_text, reason, original_digest,
                )
                created_variants.append(variant)
                results.append({"platform": platform, "status": variant.status,
                                "variant_id": variant.id, "recommendation_id": recommendation.id,
                                "final_video_sha256": variant.final_video_sha256,
                                "qa_passed": passed, "reason": reason})
                failed_quality = failed_quality or not passed
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                results.append({"platform": platform, "status": "render_failed", "reason": detail})
                render_failures.append(f"{PLATFORM_LABELS.get(platform, platform)}: {detail}")

        if created_variants and not failed_quality and not render_failures:
            edit.status = "awaiting_final_approval"
            edit.summary = (f"Rendered and inspected {len(created_variants)} platform-specific final video variant(s). "
                            "Only rights-compatible, locally available audio was used.")
            job.current_stage = "final_video_approval"
            job.status = JobStatus.AWAITING_APPROVAL.value
            job.last_error = None
        elif failed_quality:
            edit.status = "quality_failed"
            edit.summary = "At least one edited variant failed final audio or visual inspection; none is ready for approval."
            job.current_stage = "sound_research"
            job.status = JobStatus.AWAITING_SOUND.value
            job.last_error = edit.summary
        elif render_failures:
            edit.status = "render_failed"
            edit.summary = "One or more eligible platform variants could not be rendered. Regenerate after resolving the reported issue."
            job.current_stage = "sound_research"
            job.status = JobStatus.AWAITING_SOUND.value
            job.last_error = edit.summary
        elif created_variants:
            edit.status = "awaiting_final_approval"
            edit.summary = "Ready for platform-specific final video review."
        else:
            edit.status = "awaiting_licensed_audio"
            edit.summary = "No recommendation has both a usable local audio file and recorded rights for a target platform."
            job.current_stage = "sound_research"
            job.status = JobStatus.AWAITING_SOUND.value
            job.last_error = edit.summary
        edit.input_json = {**(edit.input_json or {}), "platform_results": results,
                           "blocking_failures": render_failures + (["final_quality_failed"] if failed_quality else [])}
        db.add(AuditEvent(
            job_id=job.id, actor=self.name, event_type="final_video_edit_created",
            message=edit.summary,
            payload_json={"project_id": job.project_id, "video_generation_id": video.id,
                          "sound_research_run_id": sound_run.id, "final_edit_id": edit.id,
                          "status": edit.status, "platform_results": results},
        ))
        db.commit()
        db.refresh(edit)
        return edit

    def regenerate(self, db: Session, edit_id: str) -> FinalEditRecord:
        previous = db.get(FinalEditRecord, edit_id)
        if not previous:
            raise ValueError("Final edit record was not found.")
        details = previous.input_json or {}
        return self.edit_job(
            db, previous.job_id,
            sound_overrides=details.get("sound_overrides") or {},
            rights_attested_platforms=details.get("rights_attested_platforms") or [],
            sound_research_run_id=previous.sound_research_run_id,
            force_new=True,
        )

    def approve_variant(
        self, db: Session, variant_id: str, decision: str, *, reviewer: str = "human", notes: str = "",
    ) -> tuple[FinalVideoApproval, Agent5HandoffRecord | None]:
        if decision not in {ApprovalDecisionType.APPROVED.value, ApprovalDecisionType.REJECTED.value}:
            raise ValueError("Final video decisions must be approved or rejected.")
        variant = db.get(FinalVideoVariant, variant_id)
        if not variant:
            raise ValueError("Final video variant was not found.")
        edit = db.get(FinalEditRecord, variant.final_edit_id)
        if not edit or edit.status != "awaiting_final_approval" or variant.status != "ready_for_approval":
            raise ValueError("This edited variant is not ready for final approval.")
        latest = db.query(FinalEditRecord).filter_by(
            job_id=edit.job_id, video_generation_id=edit.video_generation_id
        ).order_by(FinalEditRecord.created_at.desc(), FinalEditRecord.id.desc()).first()
        if not latest or latest.id != edit.id:
            raise ValueError("A newer final edit exists. Review that version instead.")
        digest = storage_sha256(self.storage, variant.final_video_storage_key)
        if digest != variant.final_video_sha256:
            raise ValueError("Final video changed since inspection. Regenerate the final edit before approval.")
        if decision == ApprovalDecisionType.APPROVED.value and not (variant.video_quality_report_json or {}).get("passed"):
            raise ValueError("Final quality inspection failed; this video cannot be approved.")
        approval = FinalVideoApproval(
            job_id=variant.job_id, final_video_variant_id=variant.id,
            final_video_sha256=digest, decision=decision, reviewer=reviewer, notes=notes or None,
        )
        db.add(approval)
        db.add(AuditEvent(
            job_id=variant.job_id, actor=reviewer, event_type="final_video_decision",
            message=f"Final {variant.platform} video {decision}.",
            payload_json={"final_edit_id": edit.id, "final_video_variant_id": variant.id,
                          "final_video_sha256": digest, "decision": decision, "platform": variant.platform},
        ))
        job = db.get(ProductionJob, variant.job_id)
        handoff = None
        if decision == ApprovalDecisionType.REJECTED.value:
            job.current_stage = "sound_research"
            job.status = JobStatus.AWAITING_SOUND.value
            job.last_error = f"Final {variant.platform} video was rejected. Change the sound or regenerate the final edit."
        else:
            db.flush()
            handoff = self._create_agent5_handoff_if_complete(db, edit)
            if handoff:
                edit.status = "ready_for_agent_5"
                edit.summary = "All final platform variants were approved against their exact checksums and handed off to Agent 5."
                variants = db.query(FinalVideoVariant).filter_by(final_edit_id=edit.id).order_by(
                    FinalVideoVariant.platform.asc()
                ).all()
                default_variant = variants[0]
                job.final_video_storage_key = default_variant.final_video_storage_key
                job.thumbnail_storage_key = default_variant.thumbnail_storage_key
                job.current_stage = "agent_5_handoff"
                job.status = "ready_for_agent_5"
                job.last_error = None
            else:
                job.current_stage = "final_video_approval"
                job.status = JobStatus.AWAITING_APPROVAL.value
        db.commit()
        db.refresh(approval)
        if handoff:
            db.refresh(handoff)
        return approval, handoff

    def _choose_sound(
        self,
        recommendations: list[SoundRecommendation],
        platform: str,
        video_duration: float,
        db: Session,
        *,
        override_id: str | None,
        user_attested: bool,
        scene_context: dict[str, Any],
    ) -> tuple[SoundRecommendation, AmbientAudioAsset, str, str | None, str] | dict[str, Any]:
        candidates = [item for item in recommendations if (not override_id or item.id == override_id)]
        eligible: list[tuple[float, SoundRecommendation, AmbientAudioAsset, str, str | None, list[str], str]] = []
        rejected = []
        for recommendation in candidates:
            if not recommendation.local_audio_asset_id:
                rejected.append(f"{recommendation.sound_name}: no user-provided local audio file is available; preview URLs are not downloaded.")
                continue
            audio = db.get(AmbientAudioAsset, recommendation.local_audio_asset_id)
            if not audio or not self.storage.exists(audio.storage_key):
                rejected.append(f"{recommendation.sound_name}: local audio file is missing.")
                continue
            declared = {_normal_platform(item) for item in (recommendation.legal_platforms or [])}
            if platform in declared:
                basis = "source_declared"
                attestation = None
            elif declared:
                rejected.append(f"{recommendation.sound_name}: its recorded license excludes {platform}.")
                continue
            elif override_id and user_attested:
                basis = "user_attested"
                attestation = (f"User confirmed rights for {PLATFORM_LABELS.get(platform, platform)} at final-edit time. "
                               "Nature Studio did not independently verify ownership or license terms.")
            else:
                rejected.append(f"{recommendation.sound_name}: no use permission is recorded for {platform}.")
                continue
            signal = (audio.audio_analysis_json or {}).get("signal") or {}
            quality = signal.get("quality_score")
            tags = {str(value).strip().lower() for value in audio.category_tags or []}
            rec_analysis = recommendation.analysis_json or {}
            tags.update(str(value).strip().lower() for value in rec_analysis.get("matched_tags") or [])
            environment = {str(value).strip().lower() for value in scene_context.get("environment_tags") or []}
            environment.update(str(value).strip().lower() for value in scene_context.get("ambient_audio_tags") or [])
            if not environment:
                environment = {str(value).strip().lower() for value in rec_analysis.get("scene_environment_tags") or []}
            scene_match = sorted(tag for tag in tags if tag in environment or any(tag in env or env in tag for env in environment))
            atmosphere = str((audio.audio_analysis_json or {}).get("atmosphere") or "unknown").lower()
            duration = audio.duration_sec or 0.0
            if duration < 2.0:
                rejected.append(f"{recommendation.sound_name}: source audio is too short to form a natural bed.")
                continue
            duration_fit = 2.0 if duration >= video_duration else max(-2.0, 1.0 - (video_duration - duration) / 4.0)
            quality_fit = max(0.0, min(4.0, float(quality or 0.0) / 25.0))
            environment_fit = min(6.0, 2.0 * len(scene_match))
            naturalness_fit = 2.0 if atmosphere == "peaceful" else 1.0 if atmosphere == "natural and unobtrusive" else -3.0 if atmosphere == "intense" else 0.0
            score = recommendation.suitability_score + duration_fit + quality_fit + environment_fit + naturalness_fit
            eligible.append((score, recommendation, audio, basis, attestation, scene_match, atmosphere))
        if not eligible:
            return {"status": "not_eligible", "reason": " ".join(rejected) or
                    f"No sound has confirmed use permission for {platform}.",
                    "platform_label": PLATFORM_LABELS.get(platform, platform)}
        if override_id:
            _, rec, audio, basis, attestation, scene_match, atmosphere = eligible[0]
            reason = (f"User selected '{rec.sound_name}' for {PLATFORM_LABELS.get(platform, platform)}. "
                      "The edit is allowed only because the source scope or the recorded user rights attestation covers this platform. "
                      f"Agent 3 mood/scene score: {rec.suitability_score:.2f}; local audio atmosphere: {atmosphere}; "
                      f"matched video environment tags: {', '.join(scene_match) if scene_match else 'none recorded'}.")
            return rec, audio, basis, attestation, reason
        eligible.sort(key=lambda row: (-row[0], row[1].rank, row[1].id))
        score, rec, audio, basis, attestation, scene_match, atmosphere = eligible[0]
        signal = (audio.audio_analysis_json or {}).get("signal") or {}
        reason = (
            f"Selected as the strongest eligible match for {PLATFORM_LABELS.get(platform, platform)}: "
            f"Agent 3 scene/mood score {rec.suitability_score:.2f}, local audio quality estimate "
            f"{signal.get('quality_score', 'unavailable')}/100, and {audio.duration_sec:.1f}s of source audio "
            f"for a {video_duration:.1f}s clip. Local atmosphere: {atmosphere}; matched visual environment tags: "
            f"{', '.join(scene_match) if scene_match else 'none recorded'}. Recorded usage permission covers this platform."
        )
        return rec, audio, basis, attestation, reason

    def _render_variant(
        self,
        db: Session,
        edit: FinalEditRecord,
        job: ProductionJob,
        video: VideoGeneration,
        source_asset: SourceAsset,
        recommendation: SoundRecommendation,
        audio: AmbientAudioAsset,
        platform: str,
        rights_basis: str,
        rights_attestation: str | None,
        reason: str,
        source_video_digest: str,
    ) -> tuple[FinalVideoVariant, bool]:
        audio_digest = ""
        video_key = f"videos/final_edits/{job.id}/{edit.id}/{platform}.mp4"
        thumb_key = f"videos/final_edits/{job.id}/{edit.id}/{platform}_thumb.jpg"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            source_video_path = self.storage.get_to_path(video.normalized_storage_key, tmp_dir / "agent2_source.mp4")
            selected_audio_path = self.storage.get_to_path(
                audio.storage_key, tmp_dir / f"selected_sound{Path(audio.storage_key).suffix}"
            )
            current_video_digest = sha256_file(source_video_path)
            if current_video_digest != source_video_digest:
                raise ValueError("Agent 2 source video changed while the final edit was preparing.")
            audio_digest = sha256_file(selected_audio_path)
            if audio.sha256 and audio_digest != audio.sha256:
                raise ValueError("Selected audio changed after Agent 3 analyzed it.")
            audio_info = probe_video(selected_audio_path)
            if not audio_info["has_audio"] or audio_info["has_video"]:
                raise ValueError("Selected source must be a valid audio-only file.")
            if audio_info["duration_sec"] < 2.0:
                raise ValueError("Selected source audio is shorter than two seconds.")
            source_video_info = probe_video(source_video_path)
            if not source_video_info["has_video"] or not 9.85 <= source_video_info["duration_sec"] <= 15.15:
                raise ValueError("Agent 2 source video is invalid or outside the 10–15 second range.")
            final_path = tmp_dir / "final_edited.mp4"
            output_info = normalize_video_to_spec(
                source_video_path, final_path, self.studio_cfg.video_spec,
                target_duration_sec=source_video_info["duration_sec"],
                ambient_audio_path=selected_audio_path,
            )
            if sha256_file(source_video_path) != source_video_digest:
                raise ValueError("Agent 2 source video changed during final editing.")
            if storage_sha256(self.storage, video.normalized_storage_key) != source_video_digest:
                raise ValueError("Agent 2 source video storage checksum changed during final editing.")
            self.storage.put_file(final_path, video_key, content_type="video/mp4")
            thumb_path = tmp_dir / "final_thumb.jpg"
            extract_thumbnail(final_path, thumb_path)
            self.storage.put_file(thumb_path, thumb_key, content_type="image/jpeg")
            final_digest = sha256_file(final_path)
            output_probe = _probe_streams(final_path)
            audio_report = inspect_final_audio(final_path, output_probe, self.studio_cfg.video_spec.audio_target_lufs)
            proxy = _VideoForInspection(video, video_key, output_info)
            visual_report = self.quality_inspector.run(
                proxy, source_asset.cropped_storage_key or source_asset.storage_key, use_vision=False
            )
            output_spec = self.studio_cfg.video_spec
            technical_checks = {
                "valid_video_stream": bool(output_probe.get("video")),
                "valid_audio_stream": bool(output_probe.get("audio")),
                "duration_10_15_seconds": output_spec.min_duration_sec - 0.15 <= output_info["duration_sec"] <= output_spec.max_duration_sec + 0.15,
                "vertical_9_16": output_info["width"] * 16 == output_info["height"] * 9,
                "1080x1920_output": output_info["width"] == output_spec.width and output_info["height"] == output_spec.height,
                "30_fps_output": abs(output_info["fps"] - output_spec.fps) <= 0.5,
            }
            audio_checks = audio_report["checks"]
            passed = visual_report.passed and all(technical_checks.values()) and all(item["passed"] for item in audio_checks)
            video_report = {
                **visual_report.model_dump(),
                "final_edit_id": edit.id,
                "technical_checks": technical_checks,
                "source_video_sha256": source_video_digest,
                "final_video_sha256": final_digest,
                "passed": bool(visual_report.passed and all(technical_checks.values())),
            }
            combined_audio_report = {**audio_report, "selected_sound_recommendation_id": recommendation.id,
                                     "selected_sound_asset_id": audio.id,
                                     "selected_sound_source_sha256": audio_digest,
                                     "passed": all(item["passed"] for item in audio_checks)}
            status = "ready_for_approval" if passed else "quality_failed"
            variant = FinalVideoVariant(
                final_edit_id=edit.id, job_id=job.id, video_generation_id=video.id,
                sound_recommendation_id=recommendation.id, ambient_audio_asset_id=audio.id,
                platform=platform, status=status, final_video_storage_key=video_key,
                thumbnail_storage_key=thumb_key, final_video_sha256=final_digest,
                source_video_sha256=source_video_digest, source_audio_sha256=audio_digest,
                duration_sec=output_info["duration_sec"], width=output_info["width"],
                height=output_info["height"], fps=output_info["fps"],
                audio_codec=output_info.get("audio_codec") or "aac",
                video_codec=output_info.get("video_codec") or "h264",
                video_quality_report_json=video_report, audio_quality_report_json=combined_audio_report,
                selection_reason=reason, rights_basis=rights_basis,
                rights_attestation=rights_attestation, legal_platforms=[platform],
                license_metadata_json={
                    "sound_recommendation_id": recommendation.id, "sound_name": recommendation.sound_name,
                    "creator": recommendation.creator, "source_type": recommendation.source_type,
                    "platform_track_id": recommendation.platform_track_id,
                    "original_source_url": recommendation.original_source_url,
                    "license_name": recommendation.license_name, "license_url": recommendation.license_url,
                    "attribution_required": recommendation.attribution_required,
                    "attribution_text": recommendation.attribution_text,
                    "usage_restrictions": recommendation.usage_restrictions,
                    "legal_platforms_from_source": recommendation.legal_platforms or [],
                    "final_platform": platform, "rights_basis": rights_basis,
                },
            )
            db.add(variant)
            db.flush()
            return variant, passed

    def _create_agent5_handoff_if_complete(self, db: Session, edit: FinalEditRecord) -> Agent5HandoffRecord | None:
        existing = db.query(Agent5HandoffRecord).filter_by(final_edit_id=edit.id).first()
        if existing:
            return existing
        if (edit.input_json or {}).get("blocking_failures"):
            return None
        variants = db.query(FinalVideoVariant).filter_by(final_edit_id=edit.id).order_by(
            FinalVideoVariant.platform.asc()
        ).all()
        if not variants:
            return None
        approvals = []
        for variant in variants:
            decision = db.query(FinalVideoApproval).filter_by(
                final_video_variant_id=variant.id, decision="approved",
                final_video_sha256=variant.final_video_sha256,
            ).first()
            if not decision or storage_sha256(self.storage, variant.final_video_storage_key) != variant.final_video_sha256:
                return None
            approvals.append(decision)
        job = db.get(ProductionJob, edit.job_id)
        project = db.get(ProductionProject, edit.project_id) if edit.project_id else None
        source = db.get(SourceAsset, job.source_asset_id) if job and job.source_asset_id else None
        manifest_variants = []
        for variant in variants:
            recommendation = db.get(SoundRecommendation, variant.sound_recommendation_id)
            manifest_variants.append({
                "platform": variant.platform,
                "final_video_storage_key": variant.final_video_storage_key,
                "thumbnail_storage_key": variant.thumbnail_storage_key,
                "final_video_sha256": variant.final_video_sha256,
                "duration_sec": variant.duration_sec,
                "resolution": {"width": variant.width, "height": variant.height},
                "fps": variant.fps,
                "video_codec": variant.video_codec,
                "audio_codec": variant.audio_codec,
                "sound": {
                    "recommendation_id": recommendation.id,
                    "name": recommendation.sound_name,
                    "creator": recommendation.creator,
                    "platform_track_id": recommendation.platform_track_id,
                    "source_url": recommendation.original_source_url,
                    "license_name": recommendation.license_name,
                    "license_url": recommendation.license_url,
                    "attribution_required": recommendation.attribution_required,
                    "attribution_text": recommendation.attribution_text,
                    "usage_restrictions": recommendation.usage_restrictions,
                    "legal_platforms": variant.legal_platforms,
                    "rights_basis": variant.rights_basis,
                    "rights_attestation": variant.rights_attestation,
                    "source_audio_sha256": variant.source_audio_sha256,
                },
                "approved_video_sha256": next(item.final_video_sha256 for item in approvals
                                               if item.final_video_variant_id == variant.id),
            })
        record = Agent5HandoffRecord(
            final_edit_id=edit.id, job_id=edit.job_id, project_id=edit.project_id,
            status="ready_for_agent_5",
            handoff_json={
                "agent": "agent_5_input", "status": "ready_for_agent_5",
                "job_id": job.id, "project_id": edit.project_id,
                "project": {"title": project.title if project else job.title,
                            "category": project.category if project else job.category},
                "source_photo": ({"source_asset_id": source.id, "title": source.title,
                                  "source_url": source.source_url, "creator": source.photographer,
                                  "license_name": source.license_name, "license_url": source.license_url}
                                 if source else None),
                "agent_2_video_generation_id": edit.video_generation_id,
                "final_edit_id": edit.id,
                "permitted_platforms": [variant.platform for variant in variants],
                "variants": manifest_variants,
                "automatic_publishing": False,
                "note": "Handoff metadata only. No publishing or performance analysis was performed.",
            },
        )
        db.add(record)
        db.flush()
        return record


def _normal_platform(value: str) -> str:
    item = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {"instagram": "instagram_reels", "reels": "instagram_reels",
               "youtube": "youtube_shorts", "shorts": "youtube_shorts"}
    return aliases.get(item, item)


def _unique_platforms(values: list[str]) -> list[str]:
    return list(dict.fromkeys(_normal_platform(value) for value in values))


def _probe_streams(path: Path) -> dict[str, Any]:
    ffprobe = find_media_tool("ffprobe")
    if not ffprobe:
        raise RuntimeError("ffprobe was not found.")
    proc = subprocess.run([ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                          capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode:
        raise RuntimeError("Could not inspect the final video streams.")
    payload = json.loads(proc.stdout or "{}")
    streams = payload.get("streams") or []
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    def number(item, field, fallback=0.0):
        try:
            return float(item.get(field) or fallback)
        except (TypeError, ValueError):
            return float(fallback)
    return {
        "format": payload.get("format") or {},
        "video": ({"codec": video.get("codec_name"), "duration_sec": number(video, "duration"),
                   "start_sec": number(video, "start_time"), "width": int(video.get("width") or 0),
                   "height": int(video.get("height") or 0)} if video else None),
        "audio": ({"codec": audio.get("codec_name"), "duration_sec": number(audio, "duration"),
                   "start_sec": number(audio, "start_time"), "sample_rate": int(audio.get("sample_rate") or 0),
                   "channels": int(audio.get("channels") or 0)} if audio else None),
    }


def inspect_final_audio(path: Path, streams: dict[str, Any] | None = None,
                        target_lufs: float = -20.0) -> dict[str, Any]:
    """Check audio presence, integrated loudness, peak/clipping, sync, length, and fade-out."""
    streams = streams or _probe_streams(path)
    video, audio = streams.get("video"), streams.get("audio")
    checks: list[dict[str, Any]] = []
    checks.append({"name": "selected_audio_present", "passed": bool(audio), "measured": bool(audio),
                   "threshold": "one audio stream from the selected local sound"})
    if not audio or not video:
        return {"passed": False, "checks": checks, "streams": streams, "summary": "Final audio or video stream is missing."}

    audio_duration = audio.get("duration_sec") or float((streams.get("format") or {}).get("duration") or 0)
    video_duration = video.get("duration_sec") or float((streams.get("format") or {}).get("duration") or 0)
    duration_delta = abs(audio_duration - video_duration)
    sync_delta = abs(float(audio.get("start_sec") or 0) - float(video.get("start_sec") or 0))
    checks.append({"name": "audio_video_duration_sync", "passed": duration_delta <= 0.25,
                   "measured": round(duration_delta, 3), "threshold": "<= 0.25 seconds"})
    checks.append({"name": "audio_video_start_sync", "passed": sync_delta <= 0.15,
                   "measured": round(sync_delta, 3), "threshold": "<= 0.15 seconds"})
    ffmpeg = find_media_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg was not found for final audio inspection.")
    decoded = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-t", "16", "-f", "f32le", "pipe:1"],
        capture_output=True, timeout=35, check=False,
    )
    if decoded.returncode or not decoded.stdout:
        checks.append({"name": "audio_decode_integrity", "passed": False, "measured": "decode failed",
                       "threshold": "decodable audio samples"})
        return {"passed": False, "checks": checks, "streams": streams, "summary": "Output audio could not be decoded."}
    samples = np.frombuffer(decoded.stdout, dtype="<f4").copy()
    samples = np.nan_to_num(samples, copy=False)
    peak = float(np.max(np.abs(samples), initial=0.0))
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    peak_dbfs = _dbfs(peak)
    rms_dbfs = _dbfs(rms)
    clipped_ratio = float(np.mean(np.abs(samples) >= 0.999))
    checks.append({"name": "audio_decode_integrity", "passed": True, "measured": int(samples.size),
                   "threshold": "more than zero decoded samples"})
    checks.append({"name": "audio_not_clipped", "passed": clipped_ratio < 0.001 and peak_dbfs <= -0.2,
                   "measured": {"peak_dbfs": peak_dbfs, "clipped_sample_ratio": round(clipped_ratio, 6)},
                   "threshold": "peak <= -0.2 dBFS and clipped samples < 0.1%"})

    integrated_lufs = _measure_loudness(ffmpeg, path)
    loudness_passed = integrated_lufs is not None and abs(integrated_lufs - target_lufs) <= 5.0
    checks.append({"name": "normalized_audio_level", "passed": loudness_passed,
                   "measured": integrated_lufs, "threshold": f"{target_lufs:g} LUFS ±5 LU"})
    sample_rate = int(audio.get("sample_rate") or 0)
    checks.append({"name": "audio_sample_rate", "passed": sample_rate >= 44100,
                   "measured": sample_rate, "threshold": ">= 44100 Hz"})

    window = max(1, int(16000 * 0.25))
    windows = [float(np.sqrt(np.mean(np.square(samples[start:start + window], dtype=np.float64))))
               for start in range(0, samples.size, window) if samples[start:start + window].size]
    tail_db = _dbfs(float(np.sqrt(np.mean(np.square(samples[-window:], dtype=np.float64)))))
    prior_db = _dbfs(float(np.sqrt(np.mean(np.square(samples[-2 * window:-window], dtype=np.float64))))) if samples.size > window else tail_db
    fade_drop = prior_db - tail_db
    fade_ok = tail_db <= -38.0 or fade_drop >= 3.0
    checks.append({"name": "smooth_audio_ending", "passed": fade_ok,
                   "measured": {"previous_250ms_dbfs": prior_db, "last_250ms_dbfs": tail_db,
                                "fade_drop_db": round(fade_drop, 1)},
                   "threshold": "tail <= -38 dBFS or >= 3 dB quieter than preceding 250 ms"})
    peak_window = max(windows, default=0.0)
    noise_db = _dbfs(min((value for value in windows if value > 1e-6), default=0.0))
    passed = all(item["passed"] for item in checks)
    return {
        "passed": passed, "checks": checks,
        "measurement": {"integrated_lufs": integrated_lufs, "target_lufs": target_lufs,
                        "peak_dbfs": peak_dbfs, "rms_dbfs": rms_dbfs,
                        "estimated_quiet_window_floor_dbfs": noise_db,
                        "max_250ms_rms": round(peak_window, 6), "clipped_sample_ratio": round(clipped_ratio, 6),
                        "audio_video_duration_delta_sec": round(duration_delta, 3),
                        "audio_video_start_delta_sec": round(sync_delta, 3)},
        "streams": streams,
        "summary": "Audio present and inspected." if passed else "One or more final audio checks failed.",
    }


def _measure_loudness(ffmpeg: str, path: Path) -> float | None:
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-filter_complex", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, timeout=35, check=False,
    )
    matches = re.findall(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS", proc.stderr or "")
    try:
        value = float(matches[-1]) if matches else None
        return value if value is not None and value > -69.0 else None
    except (ValueError, IndexError):
        return None


def _dbfs(value: float) -> float:
    return round(20.0 * math.log10(max(float(value), 1e-8)), 1)


class _VideoForInspection:
    """Small adapter for reusing the existing visual inspector on an edited variant."""

    def __init__(self, source: VideoGeneration, storage_key: str, info: dict[str, Any]) -> None:
        self.id = f"final-{uuid.uuid4()}"
        self.normalized_storage_key = storage_key
        self.is_synthetic_test_fixture = source.is_synthetic_test_fixture
        self.duration_sec = info["duration_sec"]
        self.width = info["width"]
        self.height = info["height"]
        self.fps = info["fps"]
