"""Database models for AI Nature Content Production Studio."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, JSONType, utcnow


def _uuid() -> str:
    return str(uuid.uuid4())


class ProductionProject(Base):
    """User-visible production container; jobs keep their own immutable history."""

    __tablename__ = "production_projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(256))
    category: Mapped[str] = mapped_column(String(64), index=True)
    # active | completed | cancelled | archived
    status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    jobs: Mapped[list[ProductionJob]] = relationship(back_populates="project")
    active_slot: Mapped[ProjectSlot | None] = relationship(back_populates="project", uselist=False)
    photo_selections: Mapped[list[ProjectPhotoSelection]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="ProjectPhotoSelection.created_at"
    )


class ProjectSlot(Base):
    """One of the three database-enforced slots for active projects."""

    __tablename__ = "project_slots"
    __table_args__ = (CheckConstraint("slot_number BETWEEN 1 AND 3", name="ck_project_slot_number"),)

    slot_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("production_projects.id", ondelete="SET NULL"), nullable=True, unique=True
    )

    project: Mapped[ProductionProject | None] = relationship(back_populates="active_slot")


class SourceAsset(Base):
    """Real nature photograph candidate (or explicitly flagged synthetic test fixture)."""

    __tablename__ = "source_assets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    origin: Mapped[str] = mapped_column(String(32), index=True)  # local_folder | pexels | unsplash | manual_upload | synthetic_fixture
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    photographer: Mapped[str | None] = mapped_column(String(256), nullable=True)
    license_name: Mapped[str] = mapped_column(String(128), default="unknown")
    license_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage_permitted: Mapped[bool] = mapped_column(Boolean, default=False)
    attribution_required: Mapped[bool] = mapped_column(Boolean, default=False)
    attribution_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Honesty invariant: NEVER claim AI-generated or synthetic fixtures are real photographs
    is_ai_generated: Mapped[bool] = mapped_column(Boolean, default=False)
    is_synthetic_test_fixture: Mapped[bool] = mapped_column(Boolean, default=False)
    authenticity_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    authenticity_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    category: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    cropped_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    dhash: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)

    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    mime_type: Mapped[str] = mapped_column(String(64), default="image/jpeg")
    file_size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    crop_retention_ratio: Mapped[float] = mapped_column(Float, default=1.0)
    exif_summary: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)

    # pending | approved | rejected
    approval_status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    approval_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    jobs: Mapped[list[ProductionJob]] = relationship(back_populates="source_asset")
    recommendations: Mapped[list[PhotoRecommendation]] = relationship(back_populates="source_asset")
    project_selections: Mapped[list[ProjectPhotoSelection]] = relationship(back_populates="source_asset")


class PhotoRecommendation(Base):
    """Ranked local or official-API photo result; Unsplash bytes are fetched only after selection."""

    __tablename__ = "photo_recommendations"
    __table_args__ = (UniqueConstraint("origin", "external_id", name="uq_photo_recommendation_source"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    origin: Mapped[str] = mapped_column(String(32), index=True)
    external_id: Mapped[str] = mapped_column(String(128))
    source_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("source_assets.id", ondelete="SET NULL"), nullable=True
    )
    category: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(256))
    description: Mapped[str] = mapped_column(Text, default="")
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    photographer: Mapped[str | None] = mapped_column(String(256), nullable=True)
    creator_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    license_name: Mapped[str] = mapped_column(String(128), default="unknown")
    license_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage_permitted: Mapped[bool] = mapped_column(Boolean, default=False)
    attribution_required: Mapped[bool] = mapped_column(Boolean, default=False)
    attribution_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_ai_generated: Mapped[bool] = mapped_column(Boolean, default=False)
    authenticity_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    preview_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    download_location: Mapped[str | None] = mapped_column(Text, nullable=True)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    analysis_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    overall_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    explanation: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    source_asset: Mapped[SourceAsset | None] = relationship(back_populates="recommendations")


class ProjectPhotoSelection(Base):
    """Unique project-to-photo association; the current production input remains on its job."""

    __tablename__ = "project_photo_selections"
    __table_args__ = (UniqueConstraint("project_id", "source_asset_id", name="uq_project_photo_selection"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_projects.id", ondelete="CASCADE"), index=True
    )
    source_asset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("source_assets.id", ondelete="CASCADE"), index=True
    )
    recommendation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("photo_recommendations.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    project: Mapped[ProductionProject] = relationship(back_populates="photo_selections")
    source_asset: Mapped[SourceAsset] = relationship(back_populates="project_selections")
    recommendation: Mapped[PhotoRecommendation | None] = relationship()


class AmbientAudioAsset(Base):
    """User-supplied local audio files with extracted metadata and analysis."""

    __tablename__ = "ambient_audio_assets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(256))
    category_tags: Mapped[list[str]] = mapped_column(JSONType, default=list)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    sample_rate: Mapped[int] = mapped_column(Integer, default=48000)
    channels: Mapped[int] = mapped_column(Integer, default=0)
    bitrate: Mapped[int] = mapped_column(Integer, default=0)
    file_format: Mapped[str] = mapped_column(String(32), default="unknown")
    audio_analysis_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    license_name: Mapped[str] = mapped_column(String(128), default="user_owned")
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_original_recording: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProductionJob(Base):
    """Single end-to-end production job orchestrated across all stages."""

    __tablename__ = "production_jobs"
    __table_args__ = (
        UniqueConstraint("project_id", "source_asset_id", name="uq_project_job_source_asset"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("production_projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(256))
    category: Mapped[str] = mapped_column(String(64), index=True)

    source_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("source_assets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    ambient_audio_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("ambient_audio_assets.id", ondelete="SET NULL"), nullable=True
    )

    # Workflow: research -> source_approval -> motion_planning -> video_generation
    #           -> quality_inspection -> human_approval -> export
    current_stage: Mapped[str] = mapped_column(String(40), default="research", index=True)
    # pending | running | awaiting_approval | completed | failed | cancelled
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)

    video_provider: Mapped[str] = mapped_column(String(32), default="manual")
    target_duration_sec: Mapped[float] = mapped_column(Float, default=12.0)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    scheduled_post_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    attempt_counts: Mapped[dict[str, int]] = mapped_column(JSONType, default=dict)
    max_retries: Mapped[int] = mapped_column(Integer, default=2)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    final_video_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    thumbnail_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    export_bundle_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    source_asset: Mapped[SourceAsset | None] = relationship(back_populates="jobs")
    project: Mapped[ProductionProject | None] = relationship(back_populates="jobs")
    stage_runs: Mapped[list[StageRun]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="StageRun.started_at"
    )
    motion_plans: Mapped[list[MotionPlanRecord]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="MotionPlanRecord.created_at"
    )
    video_generations: Mapped[list[VideoGeneration]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="VideoGeneration.created_at"
    )
    quality_inspections: Mapped[list[QualityInspection]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="QualityInspection.created_at"
    )
    sound_research_runs: Mapped[list[SoundResearchRun]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="SoundResearchRun.created_at"
    )
    final_edit_records: Mapped[list[FinalEditRecord]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="FinalEditRecord.created_at"
    )
    approvals: Mapped[list[ApprovalDecision]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="ApprovalDecision.decided_at"
    )


class StageRun(Base):
    """Immutable record of every stage attempt executed by the Master Orchestrator."""

    __tablename__ = "stage_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    stage: Mapped[str] = mapped_column(String(40), index=True)
    agent_name: Mapped[str] = mapped_column(String(64))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    # running | succeeded | failed | skipped | awaiting_human
    status: Mapped[str] = mapped_column(String(24), default="running")

    input_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    output_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    job: Mapped[ProductionJob] = relationship(back_populates="stage_runs")


class MotionPlanRecord(Base):
    """Structured JSON output produced by the Motion Director Agent."""

    __tablename__ = "motion_plans"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    planner_backend: Mapped[str] = mapped_column(String(64))  # gemini_vision | deterministic_rules
    plan_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    prompt_text: Mapped[str] = mapped_column(Text)
    negative_prompt_text: Mapped[str] = mapped_column(Text, default="")
    duration_sec: Mapped[float] = mapped_column(Float, default=12.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    job: Mapped[ProductionJob] = relationship(back_populates="motion_plans")


class VideoGeneration(Base):
    """Every raw + normalized video generation attempt."""

    __tablename__ = "video_generations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    source_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("source_assets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    motion_plan_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("motion_plans.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(32))
    external_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")  # pending | processing | completed | failed | awaiting_dropin
    raw_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    normalized_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    thumbnail_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    has_audio: Mapped[bool] = mapped_column(Boolean, default=False)
    is_synthetic_test_fixture: Mapped[bool] = mapped_column(Boolean, default=False)
    provider_response_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    ffprobe_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    job: Mapped[ProductionJob] = relationship(back_populates="video_generations")


class SoundResearchRun(Base):
    """Append-only sound discovery snapshot attached to one generated video."""

    __tablename__ = "sound_research_runs"
    __table_args__ = (
        Index("ix_sound_research_video_created", "video_generation_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("production_projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    video_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("video_generations.id", ondelete="CASCADE"), index=True
    )
    selected_recommendation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("sound_recommendations.id", use_alter=True, name="fk_sound_run_selected"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(24), default="completed")
    discovery_context_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    candidate_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    job: Mapped[ProductionJob] = relationship(back_populates="sound_research_runs")
    recommendations: Mapped[list[SoundRecommendation]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="SoundRecommendation.rank",
        foreign_keys="SoundRecommendation.run_id",
    )


class SoundRecommendation(Base):
    """One ranked sound candidate with source, statistics, and usage scope captured verbatim."""

    __tablename__ = "sound_recommendations"
    __table_args__ = (
        UniqueConstraint("run_id", "rank", name="uq_sound_recommendation_run_rank"),
        UniqueConstraint("run_id", "source_key", name="uq_sound_recommendation_run_source"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sound_research_runs.id", ondelete="CASCADE"), index=True
    )
    rank: Mapped[int] = mapped_column(Integer)
    source_key: Mapped[str] = mapped_column(String(256))
    source_type: Mapped[str] = mapped_column(String(32))  # local | tiktok_cml | manual
    platform: Mapped[str] = mapped_column(String(64))
    sound_name: Mapped[str] = mapped_column(String(256))
    creator: Mapped[str] = mapped_column(String(256), default="Unknown creator")
    preview_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    local_audio_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("ambient_audio_assets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    original_source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    platform_track_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    license_name: Mapped[str] = mapped_column(String(128), default="unknown")
    license_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    attribution_required: Mapped[bool] = mapped_column(Boolean, default=False)
    attribution_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage_restrictions: Mapped[str] = mapped_column(Text, default="")
    legal_platforms: Mapped[list[str]] = mapped_column(JSONType, default=list)
    popularity_text: Mapped[str] = mapped_column(Text, default="Unavailable")
    popularity_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    popularity_basis: Mapped[str] = mapped_column(String(64), default="unavailable")
    trending_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    statistics_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    ranking_history_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list)
    analysis_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    suitability_score: Mapped[float] = mapped_column(Float, default=0.0)
    suitability_explanation: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    run: Mapped[SoundResearchRun] = relationship(back_populates="recommendations", foreign_keys=[run_id])


class FinalEditRecord(Base):
    """One Agent 4 editing attempt for a specific Agent 2 video and Agent 3 shortlist."""

    __tablename__ = "final_edit_records"
    __table_args__ = (
        Index("ix_final_edit_video_created", "video_generation_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("production_projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    video_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("video_generations.id", ondelete="CASCADE"), index=True
    )
    sound_research_run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sound_research_runs.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[str] = mapped_column(String(32), default="pending")
    input_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    summary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    job: Mapped[ProductionJob] = relationship(back_populates="final_edit_records")
    variants: Mapped[list[FinalVideoVariant]] = relationship(
        back_populates="edit_record", cascade="all, delete-orphan", order_by="FinalVideoVariant.platform"
    )


class FinalVideoVariant(Base):
    """A rendered final video variant whose sound and platform permissions are explicit."""

    __tablename__ = "final_video_variants"
    __table_args__ = (
        UniqueConstraint("final_edit_id", "platform", name="uq_final_video_variant_edit_platform"),
        Index("ix_final_video_variant_job_platform", "job_id", "platform"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    final_edit_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("final_edit_records.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    video_generation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("video_generations.id", ondelete="CASCADE"), index=True
    )
    sound_recommendation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sound_recommendations.id", ondelete="RESTRICT"), index=True
    )
    ambient_audio_asset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("ambient_audio_assets.id", ondelete="RESTRICT"), index=True
    )
    platform: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(32), default="ready_for_approval")
    final_video_storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    thumbnail_storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    final_video_sha256: Mapped[str] = mapped_column(String(64), index=True)
    source_video_sha256: Mapped[str] = mapped_column(String(64))
    source_audio_sha256: Mapped[str] = mapped_column(String(64))
    duration_sec: Mapped[float] = mapped_column(Float)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    fps: Mapped[float] = mapped_column(Float)
    audio_codec: Mapped[str] = mapped_column(String(32), default="aac")
    video_codec: Mapped[str] = mapped_column(String(32), default="h264")
    video_quality_report_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    audio_quality_report_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    selection_reason: Mapped[str] = mapped_column(Text, default="")
    rights_basis: Mapped[str] = mapped_column(String(48))  # source_declared | user_attested
    rights_attestation: Mapped[str | None] = mapped_column(Text, nullable=True)
    legal_platforms: Mapped[list[str]] = mapped_column(JSONType, default=list)
    license_metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    edit_record: Mapped[FinalEditRecord] = relationship(back_populates="variants")


class FinalVideoApproval(Base):
    """Append-only final decision bound to the exact edited video checksum."""

    __tablename__ = "final_video_approvals"
    __table_args__ = (UniqueConstraint("final_video_variant_id", name="uq_final_video_approval_variant"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    final_video_variant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("final_video_variants.id", ondelete="CASCADE"), index=True
    )
    final_video_sha256: Mapped[str] = mapped_column(String(64))
    decision: Mapped[str] = mapped_column(String(16))  # approved | rejected
    reviewer: Mapped[str] = mapped_column(String(128), default="human")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Agent5HandoffRecord(Base):
    """Durable Agent 5 input manifest created only after all final variants are approved."""

    __tablename__ = "agent5_handoff_records"
    __table_args__ = (UniqueConstraint("final_edit_id", name="uq_agent5_handoff_final_edit"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    final_edit_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("final_edit_records.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("production_projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(32), default="ready_for_agent_5")
    handoff_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class SocialAccount(Base):
    """One explicitly authorized platform account; OAuth secrets are encrypted before persistence."""

    __tablename__ = "social_accounts"
    __table_args__ = (
        UniqueConstraint("platform", "platform_account_id", name="uq_social_account_platform_identity"),
        Index("ix_social_account_platform_status", "platform", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    platform: Mapped[str] = mapped_column(String(32), index=True)
    platform_account_id: Mapped[str] = mapped_column(String(256))
    account_name: Mapped[str] = mapped_column(String(256), default="")
    account_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="connected")
    permission_status: Mapped[str] = mapped_column(String(32), default="partial")
    scopes_json: Mapped[list[str]] = mapped_column(JSONType, default=list)
    access_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    refresh_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refresh_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    profile_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class OAuthFlowState(Base):
    """Single-use OAuth CSRF state hash; raw state values are never stored."""

    __tablename__ = "oauth_flow_states"
    __table_args__ = (Index("ix_oauth_flow_platform_expires", "platform", "expires_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    platform: Mapped[str] = mapped_column(String(32), index=True)
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PublishingRecord(Base):
    """Explicitly confirmed publication or manual handoff for an approved final video."""

    __tablename__ = "publishing_records"
    __table_args__ = (
        UniqueConstraint("final_video_variant_id", "platform", name="uq_publish_final_variant_platform"),
        UniqueConstraint("idempotency_key", name="uq_publishing_idempotency_key"),
        Index("ix_publishing_status_scheduled", "status", "scheduled_at"),
        Index("ix_publishing_account_status", "social_account_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    final_video_variant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("final_video_variants.id", ondelete="RESTRICT"), index=True
    )
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("production_jobs.id", ondelete="RESTRICT"), index=True)
    social_account_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("social_accounts.id", ondelete="SET NULL"), nullable=True
    )
    platform: Mapped[str] = mapped_column(String(32), index=True)
    mode: Mapped[str] = mapped_column(String(24), default="direct")  # direct | draft | scheduled
    status: Mapped[str] = mapped_column(String(32), default="preview")
    final_video_sha256: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(256), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    hashtags_json: Mapped[list[str]] = mapped_column(JSONType, default=list)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    scheduled_timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    privacy_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    interaction_settings_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    platform_post_id: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    remote_publish_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    platform_post_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_result_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PublishingMonitorTask(Base):
    """Persistent metric collection milestone for one published post."""

    __tablename__ = "publishing_monitor_tasks"
    __table_args__ = (
        UniqueConstraint("publishing_record_id", "window_key", name="uq_monitor_post_window"),
        Index("ix_monitor_status_due", "status", "next_attempt_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    publishing_record_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publishing_records.id", ondelete="CASCADE"), index=True
    )
    window_key: Mapped[str] = mapped_column(String(16))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MetricObservation(Base):
    """Timestamped actual metrics plus explicit unavailability and source metadata."""

    __tablename__ = "metric_observations"
    __table_args__ = (Index("ix_metric_observation_post_window", "publishing_record_id", "window_key", "observed_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    publishing_record_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publishing_records.id", ondelete="CASCADE"), index=True
    )
    monitor_task_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publishing_monitor_tasks.id", ondelete="RESTRICT"), index=True
    )
    platform: Mapped[str] = mapped_column(String(32), index=True)
    window_key: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="complete")  # complete | partial | delayed | failed
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    unavailable_metrics_json: Mapped[dict[str, str]] = mapped_column(JSONType, default=dict)
    reporting_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class QualityInspection(Base):
    """Structured inspection result from the Quality Inspector Agent."""

    __tablename__ = "quality_inspections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    video_generation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("video_generations.id", ondelete="SET NULL"), nullable=True
    )
    video_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    inspector_backend: Mapped[str] = mapped_column(String(64), default="cv_deterministic")
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    overall_score: Mapped[float] = mapped_column(Float, default=0.0)
    recommended_action: Mapped[str] = mapped_column(String(32))  # approve_ready | retry_generation | manual_review
    report_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    job: Mapped[ProductionJob] = relationship(back_populates="quality_inspections")


class ApprovalDecision(Base):
    """Explicit human gate decisions (source approval and final human approval)."""

    __tablename__ = "approval_decisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    source_asset_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("source_assets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    video_generation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("video_generations.id"), nullable=True
    )
    quality_inspection_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("quality_inspections.id"), nullable=True
    )
    video_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    gate: Mapped[str] = mapped_column(String(32))  # source_approval | human_approval
    decision: Mapped[str] = mapped_column(String(24))  # approved | rejected | request_retry
    reviewer: Mapped[str] = mapped_column(String(128), default="human")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    job: Mapped[ProductionJob] = relationship(back_populates="approvals")


class ExportBundle(Base):
    """Exported platform-ready package (NO auto-publishing in MVP)."""

    __tablename__ = "export_bundles"
    __table_args__ = (
        UniqueConstraint("job_id", "version", name="uq_export_job_version"),
        Index("uq_export_idempotency", "idempotency_key", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("production_jobs.id", ondelete="CASCADE"), index=True
    )
    video_generation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("video_generations.id"), nullable=True
    )
    approval_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("approval_decisions.id"), nullable=True
    )
    video_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    integrity_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    zip_storage_key: Mapped[str] = mapped_column(String(512))
    local_export_dir: Mapped[str] = mapped_column(Text)
    platforms: Mapped[list[str]] = mapped_column(JSONType, default=list)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditEvent(Base):
    """Append-only audit trail for orchestrator, agents, and human actions."""

    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String(64))
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    message: Mapped[str] = mapped_column(Text)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
