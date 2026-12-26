"""Bind generated videos to their source photo and enforce one job per project photo.

Revision ID: 0005_per_photo_video_jobs
Revises: 0004_photo_research
"""
from alembic import op
import sqlalchemy as sa


revision = "0005_per_photo_video_jobs"
down_revision = "0004_photo_research"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("production_jobs") as batch_op:
        batch_op.create_unique_constraint(
            "uq_project_job_source_asset", ["project_id", "source_asset_id"]
        )

    with op.batch_alter_table("video_generations") as batch_op:
        batch_op.add_column(sa.Column("source_asset_id", sa.String(36), nullable=True))
        batch_op.create_foreign_key(
            "fk_video_generations_source_asset_id", "source_assets", ["source_asset_id"], ["id"],
            ondelete="SET NULL",
        )
    op.execute(
        "UPDATE video_generations SET source_asset_id = "
        "(SELECT source_asset_id FROM production_jobs WHERE production_jobs.id = video_generations.job_id) "
        "WHERE source_asset_id IS NULL"
    )
    op.create_index("ix_video_generations_source_asset_id", "video_generations", ["source_asset_id"])


def downgrade() -> None:
    op.drop_index("ix_video_generations_source_asset_id", table_name="video_generations")
    with op.batch_alter_table("video_generations") as batch_op:
        batch_op.drop_constraint("fk_video_generations_source_asset_id", type_="foreignkey")
        batch_op.drop_column("source_asset_id")
    with op.batch_alter_table("production_jobs") as batch_op:
        batch_op.drop_constraint("uq_project_job_source_asset", type_="unique")
