"""Persist social account links, publishing confirmations, and actual metrics.

Revision ID: 0008_publishing_performance
Revises: 0007_final_video_editor
"""
from alembic import op
import sqlalchemy as sa


revision = "0008_publishing_performance"
down_revision = "0007_final_video_editor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "social_accounts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("platform_account_id", sa.String(length=256), nullable=False),
        sa.Column("account_name", sa.String(length=256), nullable=False),
        sa.Column("account_url", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("permission_status", sa.String(length=32), nullable=False),
        sa.Column("scopes_json", sa.JSON(), nullable=False),
        sa.Column("access_token_encrypted", sa.Text(), nullable=True),
        sa.Column("refresh_token_encrypted", sa.Text(), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refresh_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("profile_json", sa.JSON(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("platform", "platform_account_id", name="uq_social_account_platform_identity"),
    )
    op.create_index("ix_social_accounts_platform", "social_accounts", ["platform"])
    op.create_index("ix_social_account_platform_status", "social_accounts", ["platform", "status"])

    op.create_table(
        "oauth_flow_states",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("state_hash"),
    )
    op.create_index("ix_oauth_flow_states_platform", "oauth_flow_states", ["platform"])
    op.create_index("ix_oauth_flow_states_expires_at", "oauth_flow_states", ["expires_at"])
    op.create_index("ix_oauth_flow_platform_expires", "oauth_flow_states", ["platform", "expires_at"])

    op.create_table(
        "publishing_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("final_video_variant_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("social_account_id", sa.String(length=36), nullable=True),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("final_video_sha256", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("hashtags_json", sa.JSON(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scheduled_timezone", sa.String(length=64), nullable=True),
        sa.Column("privacy_status", sa.String(length=32), nullable=True),
        sa.Column("interaction_settings_json", sa.JSON(), nullable=False),
        sa.Column("platform_post_id", sa.String(length=256), nullable=True),
        sa.Column("remote_publish_id", sa.String(length=256), nullable=True),
        sa.Column("platform_post_url", sa.Text(), nullable=True),
        sa.Column("user_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("provider_result_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["final_video_variant_id"], ["final_video_variants.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["job_id"], ["production_jobs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["social_account_id"], ["social_accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("final_video_variant_id", "platform", name="uq_publish_final_variant_platform"),
        sa.UniqueConstraint("idempotency_key", name="uq_publishing_idempotency_key"),
    )
    for name, column in (
        ("ix_publishing_records_final_video_variant_id", "final_video_variant_id"),
        ("ix_publishing_records_job_id", "job_id"),
        ("ix_publishing_records_platform", "platform"),
        ("ix_publishing_records_final_video_sha256", "final_video_sha256"),
        ("ix_publishing_records_scheduled_at", "scheduled_at"),
        ("ix_publishing_records_platform_post_id", "platform_post_id"),
        ("ix_publishing_records_created_at", "created_at"),
    ):
        op.create_index(name, "publishing_records", [column])
    op.create_index("ix_publishing_status_scheduled", "publishing_records", ["status", "scheduled_at"])
    op.create_index("ix_publishing_account_status", "publishing_records", ["social_account_id", "status"])

    op.create_table(
        "publishing_monitor_tasks",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("publishing_record_id", sa.String(length=36), nullable=False),
        sa.Column("window_key", sa.String(length=16), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["publishing_record_id"], ["publishing_records.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("publishing_record_id", "window_key", name="uq_monitor_post_window"),
    )
    op.create_index("ix_publishing_monitor_tasks_publishing_record_id", "publishing_monitor_tasks", ["publishing_record_id"])
    op.create_index("ix_publishing_monitor_tasks_due_at", "publishing_monitor_tasks", ["due_at"])
    op.create_index("ix_monitor_status_due", "publishing_monitor_tasks", ["status", "next_attempt_at"])

    op.create_table(
        "metric_observations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("publishing_record_id", sa.String(length=36), nullable=False),
        sa.Column("monitor_task_id", sa.String(length=36), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("window_key", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=False),
        sa.Column("unavailable_metrics_json", sa.JSON(), nullable=False),
        sa.Column("reporting_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["publishing_record_id"], ["publishing_records.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["monitor_task_id"], ["publishing_monitor_tasks.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    for name, column in (
        ("ix_metric_observations_publishing_record_id", "publishing_record_id"),
        ("ix_metric_observations_monitor_task_id", "monitor_task_id"),
        ("ix_metric_observations_platform", "platform"),
        ("ix_metric_observations_observed_at", "observed_at"),
    ):
        op.create_index(name, "metric_observations", [column])
    op.create_index("ix_metric_observation_post_window", "metric_observations", ["publishing_record_id", "window_key", "observed_at"])


def downgrade() -> None:
    op.drop_index("ix_metric_observation_post_window", table_name="metric_observations")
    for name in ("ix_metric_observations_observed_at", "ix_metric_observations_platform",
                 "ix_metric_observations_monitor_task_id", "ix_metric_observations_publishing_record_id"):
        op.drop_index(name, table_name="metric_observations")
    op.drop_table("metric_observations")
    op.drop_index("ix_monitor_status_due", table_name="publishing_monitor_tasks")
    op.drop_index("ix_publishing_monitor_tasks_due_at", table_name="publishing_monitor_tasks")
    op.drop_index("ix_publishing_monitor_tasks_publishing_record_id", table_name="publishing_monitor_tasks")
    op.drop_table("publishing_monitor_tasks")
    op.drop_index("ix_publishing_account_status", table_name="publishing_records")
    op.drop_index("ix_publishing_status_scheduled", table_name="publishing_records")
    for name in ("ix_publishing_records_created_at", "ix_publishing_records_platform_post_id", "ix_publishing_records_scheduled_at",
                 "ix_publishing_records_final_video_sha256", "ix_publishing_records_platform",
                 "ix_publishing_records_job_id", "ix_publishing_records_final_video_variant_id"):
        op.drop_index(name, table_name="publishing_records")
    op.drop_table("publishing_records")
    op.drop_index("ix_oauth_flow_platform_expires", table_name="oauth_flow_states")
    op.drop_index("ix_oauth_flow_states_expires_at", table_name="oauth_flow_states")
    op.drop_index("ix_oauth_flow_states_platform", table_name="oauth_flow_states")
    op.drop_table("oauth_flow_states")
    op.drop_index("ix_social_account_platform_status", table_name="social_accounts")
    op.drop_index("ix_social_accounts_platform", table_name="social_accounts")
    op.drop_table("social_accounts")
