"""Initial schema for AI Nature Content Production Studio.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-23
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None

JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "source_assets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("origin", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(128)),
        sa.Column("source_url", sa.Text()),
        sa.Column("photographer", sa.String(256)),
        sa.Column("license_name", sa.String(128), nullable=False, server_default="unknown"),
        sa.Column("license_url", sa.Text()),
        sa.Column("usage_permitted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("attribution_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("attribution_text", sa.Text()),
        sa.Column("is_ai_generated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_synthetic_test_fixture", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("authenticity_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("authenticity_notes", sa.Text()),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("storage_key", sa.String(512), nullable=False, unique=True),
        sa.Column("cropped_storage_key", sa.String(512)),
        sa.Column("sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("dhash", sa.String(32)),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("mime_type", sa.String(64), nullable=False, server_default="image/jpeg"),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("crop_retention_ratio", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("exif_summary", JSON_TYPE, nullable=False),
        sa.Column("metadata_json", JSON_TYPE, nullable=False),
        sa.Column("approval_status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("approval_notes", sa.Text()),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_source_assets_origin", "source_assets", ["origin"])
    op.create_index("ix_source_assets_category", "source_assets", ["category"])
    op.create_index("ix_source_assets_approval_status", "source_assets", ["approval_status"])
    op.create_index("ix_source_assets_dhash", "source_assets", ["dhash"])

    op.create_table(
        "ambient_audio_assets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("category_tags", JSON_TYPE, nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False, unique=True),
        sa.Column("sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("duration_sec", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("sample_rate", sa.Integer(), nullable=False, server_default="48000"),
        sa.Column("license_name", sa.String(128), nullable=False, server_default="user_owned"),
        sa.Column("source_url", sa.Text()),
        sa.Column("is_original_recording", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "production_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("source_asset_id", sa.String(36), sa.ForeignKey("source_assets.id", ondelete="SET NULL")),
        sa.Column("ambient_audio_id", sa.String(36), sa.ForeignKey("ambient_audio_assets.id", ondelete="SET NULL")),
        sa.Column("current_stage", sa.String(40), nullable=False, server_default="research"),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("video_provider", sa.String(32), nullable=False, server_default="manual"),
        sa.Column("target_duration_sec", sa.Float(), nullable=False, server_default="12.0"),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("scheduled_post_for", sa.DateTime(timezone=True)),
        sa.Column("attempt_counts", JSON_TYPE, nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("last_error", sa.Text()),
        sa.Column("final_video_storage_key", sa.String(512)),
        sa.Column("thumbnail_storage_key", sa.String(512)),
        sa.Column("export_bundle_id", sa.String(36)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_production_jobs_category", "production_jobs", ["category"])
    op.create_index("ix_production_jobs_current_stage", "production_jobs", ["current_stage"])
    op.create_index("ix_production_jobs_status", "production_jobs", ["status"])
    op.create_index("ix_production_jobs_created_at", "production_jobs", ["created_at"])

    op.create_table(
        "stage_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("production_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage", sa.String(40), nullable=False),
        sa.Column("agent_name", sa.String(64), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(24), nullable=False, server_default="running"),
        sa.Column("input_json", JSON_TYPE, nullable=False),
        sa.Column("output_json", JSON_TYPE, nullable=False),
        sa.Column("error_message", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("duration_ms", sa.Integer()),
    )
    op.create_index("ix_stage_runs_job_id", "stage_runs", ["job_id"])
    op.create_index("ix_stage_runs_stage", "stage_runs", ["stage"])

    op.create_table(
        "motion_plans",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("production_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("planner_backend", sa.String(64), nullable=False),
        sa.Column("plan_json", JSON_TYPE, nullable=False),
        sa.Column("prompt_text", sa.Text(), nullable=False),
        sa.Column("negative_prompt_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("duration_sec", sa.Float(), nullable=False, server_default="12.0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_motion_plans_job_id", "motion_plans", ["job_id"])

    op.create_table(
        "video_generations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("production_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("motion_plan_id", sa.String(36), sa.ForeignKey("motion_plans.id", ondelete="SET NULL")),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("external_task_id", sa.String(128)),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("raw_storage_key", sa.String(512)),
        sa.Column("normalized_storage_key", sa.String(512)),
        sa.Column("thumbnail_storage_key", sa.String(512)),
        sa.Column("duration_sec", sa.Float()),
        sa.Column("width", sa.Integer()),
        sa.Column("height", sa.Integer()),
        sa.Column("fps", sa.Float()),
        sa.Column("has_audio", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_synthetic_test_fixture", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("provider_response_json", JSON_TYPE, nullable=False),
        sa.Column("ffprobe_json", JSON_TYPE, nullable=False),
        sa.Column("error_message", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_video_generations_job_id", "video_generations", ["job_id"])

    op.create_table(
        "quality_inspections",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("production_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("video_generation_id", sa.String(36), sa.ForeignKey("video_generations.id", ondelete="SET NULL")),
        sa.Column("inspector_backend", sa.String(64), nullable=False, server_default="cv_deterministic"),
        sa.Column("passed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("overall_score", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("recommended_action", sa.String(32), nullable=False),
        sa.Column("report_json", JSON_TYPE, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_quality_inspections_job_id", "quality_inspections", ["job_id"])

    op.create_table(
        "approval_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("production_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("gate", sa.String(32), nullable=False),
        sa.Column("decision", sa.String(24), nullable=False),
        sa.Column("reviewer", sa.String(128), nullable=False, server_default="human"),
        sa.Column("notes", sa.Text()),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_approval_decisions_job_id", "approval_decisions", ["job_id"])

    op.create_table(
        "export_bundles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("production_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("zip_storage_key", sa.String(512), nullable=False),
        sa.Column("local_export_dir", sa.Text(), nullable=False),
        sa.Column("platforms", JSON_TYPE, nullable=False),
        sa.Column("manifest_json", JSON_TYPE, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("job_id", "version", name="uq_export_job_version"),
    )
    op.create_index("ix_export_bundles_job_id", "export_bundles", ["job_id"])

    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36)),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("payload_json", JSON_TYPE, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_events_job_id", "audit_events", ["job_id"])
    op.create_index("ix_audit_events_event_type", "audit_events", ["event_type"])
    op.create_index("ix_audit_events_created_at", "audit_events", ["created_at"])


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_table("export_bundles")
    op.drop_table("approval_decisions")
    op.drop_table("quality_inspections")
    op.drop_table("video_generations")
    op.drop_table("motion_plans")
    op.drop_table("stage_runs")
    op.drop_table("production_jobs")
    op.drop_table("ambient_audio_assets")
    op.drop_table("source_assets")
