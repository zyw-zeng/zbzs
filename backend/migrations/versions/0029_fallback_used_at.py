"""Add fallback reply usage timestamp for rate limiting."""

import sqlalchemy as sa
from alembic import op


revision = "0029_fallback_used_at"
down_revision = "0028_fallback_replies"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("fallback_replies", sa.Column("fallback_used_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("fallback_replies", "fallback_used_at")
