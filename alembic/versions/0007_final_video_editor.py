"""Add independent final edit versions, checksum-bound decisions, and Agent 5 handoff.

Revision ID: 0007_final_video_editor
Revises: 0006_sound_research
"""
from alembic import op
import sqlalchemy as sa


revision = "0007_final_video_editor"
down_revision = "0006_sound_research"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "final_edit_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("video_generation_id", sa.String(length=36), nullable=False),
        sa.Column("sound_research_run_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("input_json", sa.JSON(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["production_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["production_projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["sound_research_run_id"], ["sound_research_runs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["video_generation_id"], ["video_generations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    for name, column in (("ix_final_edit_records_job_id", "job_id"),
                         ("ix_final_edit_records_project_id", "project_id"),
                         ("ix_final_edit_records_video_generation_id", "video_generation_id"),
                         ("ix_final_edit_records_sound_research_run_id", "sound_research_run_id"),
                         ("ix_final_edit_records_created_at", "created_at")):
        op.create_index(name, "final_edit_records", [column])
    op.create_index("ix_final_edit_video_created", "final_edit_records", ["video_generation_id", "created_at"])

    op.create_table(
        "final_video_variants",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("final_edit_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("video_generation_id", sa.String(length=36), nullable=False),
        sa.Column("sound_recommendation_id", sa.String(length=36), nullable=False),
        sa.Column("ambient_audio_asset_id", sa.String(length=36), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("final_video_storage_key", sa.String(length=512), nullable=False),
        sa.Column("thumbnail_storage_key", sa.String(length=512), nullable=False),
        sa.Column("final_video_sha256", sa.String(length=64), nullable=False),
        sa.Column("source_video_sha256", sa.String(length=64), nullable=False),
        sa.Column("source_audio_sha256", sa.String(length=64), nullable=False),
        sa.Column("duration_sec", sa.Float(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("fps", sa.Float(), nullable=False),
        sa.Column("audio_codec", sa.String(length=32), nullable=False),
        sa.Column("video_codec", sa.String(length=32), nullable=False),
        sa.Column("video_quality_report_json", sa.JSON(), nullable=False),
        sa.Column("audio_quality_report_json", sa.JSON(), nullable=False),
        sa.Column("selection_reason", sa.Text(), nullable=False),
        sa.Column("rights_basis", sa.String(length=48), nullable=False),
        sa.Column("rights_attestation", sa.Text(), nullable=True),
        sa.Column("legal_platforms", sa.JSON(), nullable=False),
        sa.Column("license_metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["ambient_audio_asset_id"], ["ambient_audio_assets.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["final_edit_id"], ["final_edit_records.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["production_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sound_recommendation_id"], ["sound_recommendations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["video_generation_id"], ["video_generations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("final_edit_id", "platform", name="uq_final_video_variant_edit_platform"),
        sa.UniqueConstraint("final_video_storage_key"),
        sa.UniqueConstraint("thumbnail_storage_key"),
    )
    for name, column in (("ix_final_video_variants_final_edit_id", "final_edit_id"),
                         ("ix_final_video_variants_job_id", "job_id"),
                         ("ix_final_video_variants_video_generation_id", "video_generation_id"),
                         ("ix_final_video_variants_sound_recommendation_id", "sound_recommendation_id"),
                         ("ix_final_video_variants_ambient_audio_asset_id", "ambient_audio_asset_id"),
                         ("ix_final_video_variants_platform", "platform"),
                         ("ix_final_video_variants_final_video_sha256", "final_video_sha256"),
                         ("ix_final_video_variants_created_at", "created_at")):
        op.create_index(name, "final_video_variants", [column])
    op.create_index("ix_final_video_variant_job_platform", "final_video_variants", ["job_id", "platform"])

    op.create_table(
        "final_video_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("final_video_variant_id", sa.String(length=36), nullable=False),
        sa.Column("final_video_sha256", sa.String(length=64), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("reviewer", sa.String(length=128), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["final_video_variant_id"], ["final_video_variants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["production_jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("final_video_variant_id", name="uq_final_video_approval_variant"),
    )
    op.create_index("ix_final_video_approvals_job_id", "final_video_approvals", ["job_id"])
    op.create_index("ix_final_video_approvals_final_video_variant_id", "final_video_approvals", ["final_video_variant_id"])
    op.create_index("ix_final_video_approvals_decided_at", "final_video_approvals", ["decided_at"])

    op.create_table(
        "agent5_handoff_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("final_edit_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("handoff_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["final_edit_id"], ["final_edit_records.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["production_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["production_projects.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("final_edit_id", name="uq_agent5_handoff_final_edit"),
    )
    op.create_index("ix_agent5_handoff_records_final_edit_id", "agent5_handoff_records", ["final_edit_id"])
    op.create_index("ix_agent5_handoff_records_job_id", "agent5_handoff_records", ["job_id"])
    op.create_index("ix_agent5_handoff_records_project_id", "agent5_handoff_records", ["project_id"])
    op.create_index("ix_agent5_handoff_records_created_at", "agent5_handoff_records", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_agent5_handoff_records_created_at", table_name="agent5_handoff_records")
    op.drop_index("ix_agent5_handoff_records_project_id", table_name="agent5_handoff_records")
    op.drop_index("ix_agent5_handoff_records_job_id", table_name="agent5_handoff_records")
    op.drop_index("ix_agent5_handoff_records_final_edit_id", table_name="agent5_handoff_records")
    op.drop_table("agent5_handoff_records")
    op.drop_index("ix_final_video_approvals_decided_at", table_name="final_video_approvals")
    op.drop_index("ix_final_video_approvals_final_video_variant_id", table_name="final_video_approvals")
    op.drop_index("ix_final_video_approvals_job_id", table_name="final_video_approvals")
    op.drop_table("final_video_approvals")
    op.drop_index("ix_final_video_variant_job_platform", table_name="final_video_variants")
    for name in ("ix_final_video_variants_created_at", "ix_final_video_variants_final_video_sha256",
                 "ix_final_video_variants_platform", "ix_final_video_variants_ambient_audio_asset_id",
                 "ix_final_video_variants_sound_recommendation_id", "ix_final_video_variants_video_generation_id",
                 "ix_final_video_variants_job_id", "ix_final_video_variants_final_edit_id"):
        op.drop_index(name, table_name="final_video_variants")
    op.drop_table("final_video_variants")
    op.drop_index("ix_final_edit_video_created", table_name="final_edit_records")
    for name in ("ix_final_edit_records_created_at", "ix_final_edit_records_sound_research_run_id",
                 "ix_final_edit_records_video_generation_id", "ix_final_edit_records_project_id",
                 "ix_final_edit_records_job_id"):
        op.drop_index(name, table_name="final_edit_records")
    op.drop_table("final_edit_records")
