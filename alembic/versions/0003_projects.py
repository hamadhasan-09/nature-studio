"""Add project containers, active project slots, and project-local photo approvals.

Revision ID: 0003_projects
Revises: 0002_integrity
"""
from alembic import op
import sqlalchemy as sa


revision = "0003_projects"
down_revision = "0002_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "production_projects",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_production_projects_category", "production_projects", ["category"])
    op.create_index("ix_production_projects_status", "production_projects", ["status"])

    op.create_table(
        "project_slots",
        sa.Column("slot_number", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("production_projects.id", ondelete="SET NULL"), nullable=True),
        sa.CheckConstraint("slot_number BETWEEN 1 AND 3", name="ck_project_slot_number"),
        sa.UniqueConstraint("project_id", name="uq_project_slots_project_id"),
    )
    op.bulk_insert(
        sa.table("project_slots", sa.column("slot_number", sa.Integer())),
        [{"slot_number": 1}, {"slot_number": 2}, {"slot_number": 3}],
    )

    with op.batch_alter_table("production_jobs") as batch_op:
        batch_op.add_column(sa.Column("project_id", sa.String(36), nullable=True))
        batch_op.create_foreign_key(
            "fk_production_jobs_project_id", "production_projects", ["project_id"], ["id"], ondelete="SET NULL"
        )
    op.create_index("ix_production_jobs_project_id", "production_jobs", ["project_id"])
    with op.batch_alter_table("approval_decisions") as batch_op:
        batch_op.add_column(sa.Column("source_asset_id", sa.String(36), nullable=True))
        batch_op.create_foreign_key(
            "fk_approval_decisions_source_asset_id", "source_assets", ["source_asset_id"], ["id"], ondelete="SET NULL"
        )
    op.create_index("ix_approval_decisions_source_asset_id", "approval_decisions", ["source_asset_id"])


def downgrade() -> None:
    op.drop_index("ix_approval_decisions_source_asset_id", table_name="approval_decisions")
    with op.batch_alter_table("approval_decisions") as batch_op:
        batch_op.drop_constraint("fk_approval_decisions_source_asset_id", type_="foreignkey")
        batch_op.drop_column("source_asset_id")
    op.drop_index("ix_production_jobs_project_id", table_name="production_jobs")
    with op.batch_alter_table("production_jobs") as batch_op:
        batch_op.drop_constraint("fk_production_jobs_project_id", type_="foreignkey")
        batch_op.drop_column("project_id")
    op.drop_table("project_slots")
    op.drop_index("ix_production_projects_status", table_name="production_projects")
    op.drop_index("ix_production_projects_category", table_name="production_projects")
    op.drop_table("production_projects")
