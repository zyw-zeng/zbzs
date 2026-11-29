"""Keep narration progress and publication identity with the live session."""

import sqlalchemy as sa
from alembic import op

revision = "0006_narration_runtime"
down_revision = "0005_narration"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("live_sessions", sa.Column("narration_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("live_sessions", sa.Column("narration_position", sa.Integer(), nullable=False, server_default=sa.text("0")))
    op.add_column("live_sessions", sa.Column("narration_publication", sa.String(120)))
    op.add_column("live_sessions", sa.Column("narration_next_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("live_sessions", "narration_next_at")
    op.drop_column("live_sessions", "narration_publication")
    op.drop_column("live_sessions", "narration_position")
    op.drop_column("live_sessions", "narration_enabled")
