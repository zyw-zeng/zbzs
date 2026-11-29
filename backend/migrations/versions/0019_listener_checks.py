"""Record independent listener observations for dispatched audio tasks."""

import sqlalchemy as sa
from alembic import op


revision = "0019_listener_checks"
down_revision = "0018_session_status_reason"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "listener_checks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("playback_tasks.id"), nullable=False),
        sa.Column("recorded_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delay_ms", sa.Integer()),
        sa.Column("device_label", sa.String(64)),
        sa.Column("note", sa.String(240)),
        sa.CheckConstraint("result IN ('audible', 'partial', 'not_audible')", name="ck_listener_check_result"),
        sa.CheckConstraint("delay_ms IS NULL OR (delay_ms >= 0 AND result != 'not_audible')", name="ck_listener_check_delay"),
    )
    op.create_index("ix_listener_checks_task_observation", "listener_checks", ["task_id", "observed_at", "recorded_at", "id"])


def downgrade():
    op.drop_index("ix_listener_checks_task_observation", table_name="listener_checks")
    op.drop_table("listener_checks")
