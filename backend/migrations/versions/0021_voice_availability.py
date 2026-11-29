"""Keep a monotonic version of approved voice availability."""

import sqlalchemy as sa
from alembic import op


revision = "0021_voice_availability"
down_revision = "0020_auth_refresh_deadline"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("voice_profiles", sa.Column("availability_revision", sa.Integer(), nullable=False, server_default="1"))


def downgrade():
    op.drop_column("voice_profiles", "availability_revision")
