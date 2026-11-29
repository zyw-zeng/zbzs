"""Record why a live assistant scene changed state."""

import sqlalchemy as sa
from alembic import op


revision = "0018_session_status_reason"
down_revision = "0017_voice_preview"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("live_sessions", sa.Column("status_reason_code", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("live_sessions", "status_reason_code")
