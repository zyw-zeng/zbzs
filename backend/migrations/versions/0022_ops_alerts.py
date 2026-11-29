"""Persist operator notification episodes and their delivery attempts."""

import sqlalchemy as sa
from alembic import op


revision = "0022_ops_alerts"
down_revision = "0021_voice_availability"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ops_alert_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("scope_id", sa.String(36), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_id", sa.String(36), nullable=True),
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    opened = sa.text("resolved_at IS NULL")
    due = sa.text("resolved_at IS NULL AND delivered_at IS NULL")
    op.create_index("uq_ops_alert_open_scope", "ops_alert_events", ["code", "scope_id"], unique=True,
                    sqlite_where=opened, postgresql_where=opened)
    op.create_index("ix_ops_alert_due", "ops_alert_events", ["next_attempt_at", "opened_at"],
                    sqlite_where=due, postgresql_where=due)
    op.create_index("ix_ops_alert_events_resolved_at", "ops_alert_events", ["resolved_at"])


def downgrade():
    op.drop_table("ops_alert_events")
