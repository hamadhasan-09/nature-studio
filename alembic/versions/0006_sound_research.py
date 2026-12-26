"""Persist sound discovery history and per-video ranked recommendations.

Revision ID: 0006_sound_research
Revises: 0005_per_photo_video_jobs
"""
from alembic import op
import sqlalchemy as sa


revision = "0006_sound_research"
down_revision = "0005_per_photo_video_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("ambient_audio_assets") as batch_op:
        batch_op.add_column(sa.Column("channels", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("bitrate", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("file_format", sa.String(length=32), nullable=False, server_default="unknown"))
        batch_op.add_column(sa.Column("audio_analysis_json", sa.JSON(), nullable=False, server_default="{}"))

    op.create_table(
        "sound_research_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("video_generation_id", sa.String(length=36), nullable=False),
        sa.Column("selected_recommendation_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("discovery_context_json", sa.JSON(), nullable=False),
        sa.Column("candidate_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["production_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["production_projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["video_generation_id"], ["video_generations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sound_research_runs_job_id", "sound_research_runs", ["job_id"])
    op.create_index("ix_sound_research_runs_project_id", "sound_research_runs", ["project_id"])
    op.create_index("ix_sound_research_runs_video_generation_id", "sound_research_runs", ["video_generation_id"])
    op.create_index("ix_sound_research_runs_created_at", "sound_research_runs", ["created_at"])
    op.create_index("ix_sound_research_video_created", "sound_research_runs", ["video_generation_id", "created_at"])

    op.create_table(
        "sound_recommendations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("source_key", sa.String(length=256), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("platform", sa.String(length=64), nullable=False),
        sa.Column("sound_name", sa.String(length=256), nullable=False),
        sa.Column("creator", sa.String(length=256), nullable=False),
        sa.Column("preview_url", sa.Text(), nullable=True),
        sa.Column("local_audio_asset_id", sa.String(length=36), nullable=True),
        sa.Column("original_source_url", sa.Text(), nullable=True),
        sa.Column("platform_track_id", sa.String(length=128), nullable=True),
        sa.Column("duration_sec", sa.Float(), nullable=True),
        sa.Column("license_name", sa.String(length=128), nullable=False),
        sa.Column("license_url", sa.Text(), nullable=True),
        sa.Column("attribution_required", sa.Boolean(), nullable=False),
        sa.Column("attribution_text", sa.Text(), nullable=True),
        sa.Column("usage_restrictions", sa.Text(), nullable=False),
        sa.Column("legal_platforms", sa.JSON(), nullable=False),
        sa.Column("popularity_text", sa.Text(), nullable=False),
        sa.Column("popularity_value", sa.Float(), nullable=True),
        sa.Column("popularity_basis", sa.String(length=64), nullable=False),
        sa.Column("trending_rank", sa.Integer(), nullable=True),
        sa.Column("statistics_date", sa.String(length=10), nullable=True),
        sa.Column("ranking_history_json", sa.JSON(), nullable=False),
        sa.Column("analysis_json", sa.JSON(), nullable=False),
        sa.Column("suitability_score", sa.Float(), nullable=False),
        sa.Column("suitability_explanation", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["sound_research_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["local_audio_asset_id"], ["ambient_audio_assets.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "rank", name="uq_sound_recommendation_run_rank"),
        sa.UniqueConstraint("run_id", "source_key", name="uq_sound_recommendation_run_source"),
    )
    op.create_index("ix_sound_recommendations_run_id", "sound_recommendations", ["run_id"])
    op.create_index("ix_sound_recommendations_local_audio_asset_id", "sound_recommendations", ["local_audio_asset_id"])
    with op.batch_alter_table("sound_research_runs") as batch_op:
        batch_op.create_foreign_key(
            "fk_sound_run_selected", "sound_recommendations", ["selected_recommendation_id"], ["id"]
        )


def downgrade() -> None:
    op.drop_index("ix_sound_research_video_created", table_name="sound_research_runs")
    with op.batch_alter_table("sound_research_runs") as batch_op:
        batch_op.drop_constraint("fk_sound_run_selected", type_="foreignkey")
    op.drop_index("ix_sound_recommendations_local_audio_asset_id", table_name="sound_recommendations")
    op.drop_index("ix_sound_recommendations_run_id", table_name="sound_recommendations")
    op.drop_table("sound_recommendations")
    op.drop_index("ix_sound_research_runs_created_at", table_name="sound_research_runs")
    op.drop_index("ix_sound_research_runs_video_generation_id", table_name="sound_research_runs")
    op.drop_index("ix_sound_research_runs_project_id", table_name="sound_research_runs")
    op.drop_index("ix_sound_research_runs_job_id", table_name="sound_research_runs")
    op.drop_table("sound_research_runs")
    with op.batch_alter_table("ambient_audio_assets") as batch_op:
        batch_op.drop_column("audio_analysis_json")
        batch_op.drop_column("file_format")
        batch_op.drop_column("bitrate")
        batch_op.drop_column("channels")
