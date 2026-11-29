"""Persist production and transport timing evidence for delivery traces."""

import sqlalchemy as sa
from alembic import op

revision = "0009_delivery_trace"
down_revision = "0008_runtime_workers"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("generation_started_at", "audio_ready_at", "dispatched_at"):
        op.add_column("playback_tasks", sa.Column(name, sa.DateTime(timezone=True)))


def downgrade():
    for name in ("dispatched_at", "audio_ready_at", "generation_started_at"):
        op.drop_column("playback_tasks", name)
