"""Database models for AI Nature Content Production Studio."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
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


class AmbientAudioAsset(Base):
    """Real field-recorded ambient nature audio assets."""

    __tablename__ = "ambient_audio_assets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(256))
    category_tags: Mapped[list[str]] = mapped_column(JSONType, default=list)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    sample_rate: Mapped[int] = mapped_column(Integer, default=48000)
    license_name: Mapped[str] = mapped_column(String(128), default="user_owned")
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_original_recording: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProductionJob(Base):
    """Single end-to-end production job orchestrated across all stages."""

    __tablename__ = "production_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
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
