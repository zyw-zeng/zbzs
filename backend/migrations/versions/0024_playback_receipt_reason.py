"""Store an optional allowlisted device receipt reason."""

import sqlalchemy as sa
from alembic import op


revision = "0024_playback_receipt_reason"
down_revision = "0023_provider_usage"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("playback_receipts", sa.Column("error_code", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("playback_receipts", "error_code")
