"""Index the time ranges used by frequent operations snapshots."""

from alembic import op


revision = "0015_operations_time_indexes"
down_revision = "0014_narration_audio"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_playback_tasks_expires_at", "playback_tasks", ["expires_at"])
    op.create_index("ix_live_incidents_occurred_at", "live_incidents", ["occurred_at"])


def downgrade():
    op.drop_index("ix_live_incidents_occurred_at", table_name="live_incidents")
    op.drop_index("ix_playback_tasks_expires_at", table_name="playback_tasks")
