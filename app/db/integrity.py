"""Validate production relationships and keep review history append-only."""
from __future__ import annotations

import re

from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from app.db.models import (
    AmbientAudioAsset, ApprovalDecision, AuditEvent, ExportBundle, MotionPlanRecord, PhotoRecommendation,
    ProductionJob, ProductionProject, ProjectPhotoSelection, QualityInspection,
    SourceAsset, StageRun, VideoGeneration,
    SoundResearchRun, SoundRecommendation,
    Agent5HandoffRecord, FinalEditRecord, FinalVideoApproval, FinalVideoVariant,
    SocialAccount, OAuthFlowState, PublishingRecord, PublishingMonitorTask, MetricObservation,
)


def _get(session: Session, model, identifier):
    if not identifier:
        return None
    return next((item for item in session.new if isinstance(item, model) and item.id == identifier),
                None) or session.get(model, identifier)


def _require_job(session: Session, item) -> None:
    if not _get(session, ProductionJob, item.job_id):
        raise ValueError("Production record refers to a missing job.")


@event.listens_for(Session, "before_flush")
def validate_production_records(session: Session, _context, _instances) -> None:
    protected = (ProductionJob, SourceAsset, VideoGeneration, QualityInspection,
                 ApprovalDecision, ExportBundle, StageRun, MotionPlanRecord, AuditEvent,
                 ProjectPhotoSelection, SoundResearchRun, SoundRecommendation)
    protected = protected + (FinalEditRecord, FinalVideoVariant, FinalVideoApproval, Agent5HandoffRecord)
    protected = protected + (MetricObservation,)
    if any(isinstance(item, protected) for item in session.deleted):
        raise ValueError("Production records and audit history cannot be deleted.")
    for item in session.dirty:
        if isinstance(item, (ApprovalDecision, AuditEvent)) and session.is_modified(item):
            raise ValueError("Approval and audit history are append-only.")
        if isinstance(item, SoundRecommendation) and session.is_modified(item):
            raise ValueError("Sound recommendation history is append-only.")
        if isinstance(item, SoundResearchRun) and session.is_modified(item):
            changed = {
                attr.key for attr in sa_inspect(item).attrs
                if attr.history.has_changes()
            }
            if changed - {"selected_recommendation_id"}:
                raise ValueError("Sound research history is append-only; only its selected recommendation may change.")
        if isinstance(item, FinalEditRecord) and session.is_modified(item):
            changed = {attr.key for attr in sa_inspect(item).attrs if attr.history.has_changes()}
            if changed - {"status", "summary", "input_json"}:
                raise ValueError("Final edit history cannot change its project, video, or sound research input.")
        if isinstance(item, (FinalVideoVariant, FinalVideoApproval, Agent5HandoffRecord)) and session.is_modified(item):
            raise ValueError("Sound, final-edit, approval, and Agent 5 handoff records are append-only.")
        if isinstance(item, PublishingRecord) and session.is_modified(item):
            changed = {attr.key for attr in sa_inspect(item).attrs if attr.history.has_changes()}
            immutable = {"final_video_variant_id", "job_id", "platform", "final_video_sha256", "idempotency_key"}
            if item.user_confirmed_at is not None:
                immutable |= {"mode", "title", "description", "hashtags_json", "scheduled_at",
                              "scheduled_timezone", "privacy_status", "interaction_settings_json", "social_account_id"}
            was_overdue_schedule = "needs_reconfirmation" in (sa_inspect(item).attrs.status.history.deleted or [])
            if was_overdue_schedule:
                immutable -= {"scheduled_at", "scheduled_timezone", "social_account_id"}
            is_first_confirmation = (item.user_confirmed_at is not None
                                     and sa_inspect(item).attrs.user_confirmed_at.history.has_changes()
                                     and "preview" in (sa_inspect(item).attrs.status.history.deleted or []))
            if is_first_confirmation:
                # Account choice is bound atomically with the user's first confirmation.
                immutable.discard("social_account_id")
            if changed & immutable:
                raise ValueError("Confirmed publishing content and its approved video binding are immutable.")
        if isinstance(item, PublishingMonitorTask) and session.is_modified(item):
            changed = {attr.key for attr in sa_inspect(item).attrs if attr.history.has_changes()}
            if changed - {"next_attempt_at", "status", "attempt_count", "last_error", "completed_at"}:
                raise ValueError("Publishing monitoring task definition is immutable.")
        if isinstance(item, ProjectPhotoSelection) and session.is_modified(item):
            raise ValueError("Project photo selection history is append-only.")
    for job in (item for item in session.new.union(session.dirty) if isinstance(item, ProductionJob)):
        if job.project_id and not _get(session, ProductionProject, job.project_id):
            raise ValueError("Production job refers to a missing project.")
        if job.export_bundle_id:
            bundle = _get(session, ExportBundle, job.export_bundle_id)
            if not bundle or bundle.job_id != job.id:
                raise ValueError("Job export refers to another job's bundle or a missing bundle.")
    for item in session.new:
        if isinstance(item, PhotoRecommendation) and item.source_asset_id:
            asset = _get(session, SourceAsset, item.source_asset_id)
            if not asset:
                raise ValueError("Photo recommendation refers to a missing source asset.")
        if isinstance(item, ProjectPhotoSelection):
            project = _get(session, ProductionProject, item.project_id)
            asset = _get(session, SourceAsset, item.source_asset_id)
            if not project or not asset:
                raise ValueError("Project photo selection refers to a missing project or source asset.")
            if item.recommendation_id:
                recommendation = _get(session, PhotoRecommendation, item.recommendation_id)
                if not recommendation or recommendation.source_asset_id != item.source_asset_id:
                    raise ValueError("Project photo selection does not match its recommendation source.")
        if isinstance(item, (VideoGeneration, QualityInspection, ApprovalDecision,
                             ExportBundle, StageRun, MotionPlanRecord, SoundResearchRun)):
            _require_job(session, item)
        if isinstance(item, SoundResearchRun):
            video = _get(session, VideoGeneration, item.video_generation_id)
            job = _get(session, ProductionJob, item.job_id)
            if not video or video.job_id != item.job_id or not job:
                raise ValueError("Sound research video must belong to its production job.")
            if item.project_id != job.project_id:
                raise ValueError("Sound research project must match its production job.")
            if item.selected_recommendation_id:
                selected = _get(session, SoundRecommendation, item.selected_recommendation_id)
                if not selected or selected.run_id != item.id:
                    raise ValueError("Selected sound recommendation must belong to the same research run.")
        if isinstance(item, SoundRecommendation):
            run = _get(session, SoundResearchRun, item.run_id)
            if not run:
                raise ValueError("Sound recommendation refers to a missing research run.")
            if item.local_audio_asset_id and not _get(session, AmbientAudioAsset, item.local_audio_asset_id):
                raise ValueError("Sound recommendation refers to a missing local audio asset.")
        if isinstance(item, FinalEditRecord):
            job = _get(session, ProductionJob, item.job_id)
            video = _get(session, VideoGeneration, item.video_generation_id)
            sound_run = _get(session, SoundResearchRun, item.sound_research_run_id)
            if (not job or not video or video.job_id != job.id or item.project_id != job.project_id
                    or not sound_run or sound_run.job_id != job.id
                    or sound_run.project_id != job.project_id or sound_run.video_generation_id != video.id):
                raise ValueError("Final edit must match one project's video and its Agent 3 sound run.")
        if isinstance(item, FinalVideoVariant):
            edit = _get(session, FinalEditRecord, item.final_edit_id)
            job = _get(session, ProductionJob, item.job_id)
            video = _get(session, VideoGeneration, item.video_generation_id)
            recommendation = _get(session, SoundRecommendation, item.sound_recommendation_id)
            audio = _get(session, AmbientAudioAsset, item.ambient_audio_asset_id)
            if (not edit or edit.job_id != item.job_id or not job or not video or video.job_id != job.id
                    or edit.video_generation_id != video.id or not recommendation
                    or recommendation.run_id != edit.sound_research_run_id or not audio
                    or recommendation.local_audio_asset_id != audio.id):
                raise ValueError("Final video variant has mismatched project, video, sound, or audio asset links.")
            if item.platform not in (item.legal_platforms or []):
                raise ValueError("Final video variant platform must be covered by its recorded rights.")
            if item.rights_basis == "user_attested" and not item.rights_attestation:
                raise ValueError("User-attested platform rights require a durable attestation.")
            if item.status == "ready_for_approval" and not (
                (item.video_quality_report_json or {}).get("passed")
                and (item.audio_quality_report_json or {}).get("passed")
            ):
                raise ValueError("A final variant can be ready only after both visual and audio QA pass.")
        if isinstance(item, FinalVideoApproval):
            variant = _get(session, FinalVideoVariant, item.final_video_variant_id)
            if (not variant or variant.job_id != item.job_id or item.decision not in {"approved", "rejected"}
                    or item.final_video_sha256 != variant.final_video_sha256):
                raise ValueError("Final approval must match the exact final-video variant checksum.")
            if item.decision == "approved" and not (
                variant.status == "ready_for_approval"
                and (variant.video_quality_report_json or {}).get("passed")
                and (variant.audio_quality_report_json or {}).get("passed")
            ):
                raise ValueError("A final video cannot be approved unless both visual and audio quality inspections passed.")
        if isinstance(item, Agent5HandoffRecord):
            edit = _get(session, FinalEditRecord, item.final_edit_id)
            if not edit or edit.job_id != item.job_id or edit.project_id != item.project_id:
                raise ValueError("Agent 5 handoff must match its project and final edit.")
            variants = [v for v in session.new if isinstance(v, FinalVideoVariant) and v.final_edit_id == edit.id]
            if not variants:
                variants = session.query(FinalVideoVariant).filter_by(final_edit_id=edit.id).all()
            if not variants:
                raise ValueError("Agent 5 handoff requires at least one approved final-video variant.")
            for variant in variants:
                if variant.status != "ready_for_approval":
                    raise ValueError("Only quality-approved final variants can be handed off to Agent 5.")
                approval = session.query(FinalVideoApproval).filter_by(
                    final_video_variant_id=variant.id, decision="approved",
                    final_video_sha256=variant.final_video_sha256,
                ).first()
                if not approval:
                    raise ValueError("Every handed-off final variant must have matching checksum-bound approval.")
        if isinstance(item, SocialAccount):
            if item.platform not in {"tiktok", "instagram", "youtube"}:
                raise ValueError("Connected account uses an unsupported platform.")
            if item.status == "connected" and not item.access_token_encrypted:
                raise ValueError("A connected social account requires protected OAuth credentials.")
        if isinstance(item, OAuthFlowState):
            if item.platform not in {"tiktok", "instagram", "youtube"}:
                raise ValueError("OAuth flow state uses an unsupported platform.")
        if isinstance(item, PublishingRecord):
            variant = _get(session, FinalVideoVariant, item.final_video_variant_id)
            job = _get(session, ProductionJob, item.job_id)
            approval = (session.query(FinalVideoApproval).filter_by(
                final_video_variant_id=item.final_video_variant_id,
                decision="approved", final_video_sha256=item.final_video_sha256,
            ).first() if variant else None)
            if (not variant or not job or variant.job_id != job.id or variant.platform != item.platform
                    or variant.final_video_sha256 != item.final_video_sha256
                    or item.platform not in (variant.legal_platforms or []) or not approval):
                raise ValueError("Publishing requires the matching checksum-approved, platform-licensed Agent 4 video.")
            if item.social_account_id and not _get(session, SocialAccount, item.social_account_id):
                raise ValueError("Publishing record refers to a missing connected account.")
            if item.status == "published" and not item.platform_post_id:
                raise ValueError("A post can be marked published only after the platform returns a post ID.")
            if item.user_confirmed_at and item.mode == "scheduled" and not item.scheduled_at:
                raise ValueError("A confirmed scheduled post must include its publication time.")
        if isinstance(item, PublishingMonitorTask):
            post = _get(session, PublishingRecord, item.publishing_record_id)
            if not post or post.status not in {"published", "scheduled_remote"}:
                raise ValueError("Monitoring tasks require a published or remote-scheduled platform post.")
        if isinstance(item, MetricObservation):
            post = _get(session, PublishingRecord, item.publishing_record_id)
            task = _get(session, PublishingMonitorTask, item.monitor_task_id)
            if (not post or not task or task.publishing_record_id != post.id
                    or task.window_key != item.window_key or post.platform != item.platform):
                raise ValueError("Metric observation must match its platform post and monitoring window.")
        if isinstance(item, VideoGeneration) and item.motion_plan_id:
            plan = _get(session, MotionPlanRecord, item.motion_plan_id)
            if not plan or plan.job_id != item.job_id:
                raise ValueError("Video motion plan belongs to another job or is missing.")
        if isinstance(item, VideoGeneration) and item.source_asset_id:
            asset = _get(session, SourceAsset, item.source_asset_id)
            job = _get(session, ProductionJob, item.job_id)
            plan = _get(session, MotionPlanRecord, item.motion_plan_id) if item.motion_plan_id else None
            if not asset or not job or job.source_asset_id != asset.id:
                raise ValueError("Video source photograph does not match its production job.")
            if plan and (plan.plan_json or {}).get("source_asset_id") != asset.id:
                raise ValueError("Video source photograph does not match its motion plan.")
        if isinstance(item, QualityInspection) and item.video_generation_id:
            video = _get(session, VideoGeneration, item.video_generation_id)
            if not video or video.job_id != item.job_id:
                raise ValueError("Quality inspection refers to another job's video or a missing video.")
        if isinstance(item, ApprovalDecision) and item.gate == "human_approval" and item.decision == "approved":
            video = _get(session, VideoGeneration, item.video_generation_id)
            qa = _get(session, QualityInspection, item.quality_inspection_id)
            if (not video or video.job_id != item.job_id or not qa or qa.job_id != item.job_id
                    or qa.video_generation_id != video.id or not qa.passed
                    or not item.video_sha256 or not re.fullmatch(r"[0-9a-f]{64}", item.video_sha256)
                    or qa.video_sha256 != item.video_sha256 or video.sha256 != item.video_sha256):
                raise ValueError("Final approval must reference a passing, checksum-bound review for this job.")
        if isinstance(item, ExportBundle) and item.integrity_status == "verified":
            approval = _get(session, ApprovalDecision, item.approval_id)
            if (not approval or approval.job_id != item.job_id or approval.decision != "approved"
                    or approval.video_generation_id != item.video_generation_id
                    or not item.video_sha256 or approval.video_sha256 != item.video_sha256):
                raise ValueError("Export must reference the matching approved video version.")
        if isinstance(item, AuditEvent) and item.job_id:
            _require_job(session, item)
