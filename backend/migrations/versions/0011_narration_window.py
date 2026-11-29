"""Store optional daily playback hours on the draft and immutable narration version."""

import sqlalchemy as sa
from alembic import op

revision = "0011_narration_window"
down_revision = "0010_faq_withdrawal"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("narration_scripts", "narration_versions"):
        op.add_column(table, sa.Column("playback_window", sa.JSON(none_as_null=True), nullable=True))


def downgrade():
    for table in ("narration_versions", "narration_scripts"):
        op.drop_column(table, "playback_window")
