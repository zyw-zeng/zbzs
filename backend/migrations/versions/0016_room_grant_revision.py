"""Version room authorization records across Web and operator changes."""

import sqlalchemy as sa
from alembic import op


revision = "0016_room_grant_revision"
down_revision = "0015_operations_time_indexes"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("room_grants", sa.Column("revision", sa.Integer(), nullable=False, server_default="1"))


def downgrade():
    op.drop_column("room_grants", "revision")
