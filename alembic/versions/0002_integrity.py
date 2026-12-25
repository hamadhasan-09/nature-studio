"""Bind reviews and exports to exact video bytes.

Revision ID: 0002_integrity
Revises: 0001_initial_schema
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_integrity"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Legacy decisions remain unbound. They cannot authorize a new export.
    op.add_column("video_generations", sa.Column("sha256", sa.String(64)))
    op.add_column("quality_inspections", sa.Column("video_sha256", sa.String(64)))
    for table, column, target in (
        ("approval_decisions", "video_generation_id", "video_generations"),
        ("approval_decisions", "quality_inspection_id", "quality_inspections"),
        ("export_bundles", "video_generation_id", "video_generations"),
        ("export_bundles", "approval_id", "approval_decisions"),
    ):
        if op.get_bind().dialect.name == "sqlite":
            op.execute(sa.text(
                f"ALTER TABLE {table} ADD COLUMN {column} VARCHAR(36) REFERENCES {target}(id)"
            ))
        else:
            op.add_column(table, sa.Column(column, sa.String(36)))
            op.create_foreign_key(f"fk_{table}_{column}", table, target, [column], ["id"])
    op.add_column("approval_decisions", sa.Column("video_sha256", sa.String(64)))
    op.add_column("export_bundles", sa.Column("video_sha256", sa.String(64)))
    op.add_column("export_bundles", sa.Column("idempotency_key", sa.String(64)))
    op.add_column("export_bundles", sa.Column("integrity_status", sa.String(24)))
    op.create_index("uq_export_idempotency", "export_bundles", ["idempotency_key"], unique=True)
    # Align the original migration's indexes with the ORM definitions.
    op.create_index("ix_source_assets_sha256", "source_assets", ["sha256"], unique=True, if_not_exists=True)
    op.create_index("ix_ambient_audio_assets_sha256", "ambient_audio_assets", ["sha256"], unique=True, if_not_exists=True)
    op.create_index("ix_production_jobs_source_asset_id", "production_jobs", ["source_asset_id"], if_not_exists=True)


def downgrade() -> None:
    raise RuntimeError("Integrity history cannot be downgraded. Restore a verified backup instead.")
