"""Keep the original refresh deadline of new authentication sessions."""

import sqlalchemy as sa
from alembic import op


revision = "0020_auth_refresh_deadline"
down_revision = "0019_listener_checks"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("auth_sessions", sa.Column("refresh_deadline_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("auth_sessions", "refresh_deadline_at")
