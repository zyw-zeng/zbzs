"""Add narration_segment to track segment-level narration playback."""

import sqlalchemy as sa
from alembic import op


revision = "0036_narration_segment"
down_revision = "0035_narration_generation"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("live_sessions") as batch:
        batch.add_column(sa.Column("narration_segment", sa.Integer(), nullable=False, server_default=sa.text("0")))


def downgrade():
    with op.batch_alter_table("live_sessions") as batch:
        batch.drop_column("narration_segment")
