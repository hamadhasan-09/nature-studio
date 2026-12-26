"""Persist ranked photo recommendations and project selections.

Revision ID: 0004_photo_research
Revises: 0003_projects
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0004_photo_research"
down_revision = "0003_projects"
branch_labels = None
depends_on = None

JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "photo_recommendations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("origin", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(128), nullable=False),
        sa.Column("source_asset_id", sa.String(36), sa.ForeignKey("source_assets.id", ondelete="SET NULL")),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_url", sa.Text()),
        sa.Column("photographer", sa.String(256)),
        sa.Column("creator_url", sa.Text()),
        sa.Column("license_name", sa.String(128), nullable=False, server_default="unknown"),
        sa.Column("license_url", sa.Text()),
        sa.Column("usage_permitted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("attribution_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("attribution_text", sa.Text()),
        sa.Column("is_ai_generated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("authenticity_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("preview_url", sa.Text()),
        sa.Column("image_url", sa.Text()),
        sa.Column("download_location", sa.Text()),
        sa.Column("width", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("analysis_json", JSON_TYPE, nullable=False),
        sa.Column("overall_score", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("explanation", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("origin", "external_id", name="uq_photo_recommendation_source"),
    )
    op.create_index("ix_photo_recommendations_origin", "photo_recommendations", ["origin"])
    op.create_index("ix_photo_recommendations_category", "photo_recommendations", ["category"])
    op.create_index("ix_photo_recommendations_overall_score", "photo_recommendations", ["overall_score"])

    op.create_table(
        "project_photo_selections",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("production_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_asset_id", sa.String(36), sa.ForeignKey("source_assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("recommendation_id", sa.String(36), sa.ForeignKey("photo_recommendations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("project_id", "source_asset_id", name="uq_project_photo_selection"),
    )
    op.create_index("ix_project_photo_selections_project_id", "project_photo_selections", ["project_id"])
    op.create_index("ix_project_photo_selections_source_asset_id", "project_photo_selections", ["source_asset_id"])


def downgrade() -> None:
    op.drop_index("ix_project_photo_selections_source_asset_id", table_name="project_photo_selections")
    op.drop_index("ix_project_photo_selections_project_id", table_name="project_photo_selections")
    op.drop_table("project_photo_selections")
    op.drop_index("ix_photo_recommendations_overall_score", table_name="photo_recommendations")
    op.drop_index("ix_photo_recommendations_category", table_name="photo_recommendations")
    op.drop_index("ix_photo_recommendations_origin", table_name="photo_recommendations")
    op.drop_table("photo_recommendations")
