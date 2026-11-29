"""Persist reply decisions and their published evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0004_reply_decisions"
down_revision = "0003_knowledge"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("comment_events", sa.Column("reply_action", sa.String(12)))
    op.add_column("comment_events", sa.Column("reason_code", sa.String(40)))
    op.add_column("comment_events", sa.Column("evidence", sa.JSON(none_as_null=True)))
    op.add_column("comment_events", sa.Column("reply_policy_version", sa.Integer()))


def downgrade():
    op.drop_column("comment_events", "reply_policy_version")
    op.drop_column("comment_events", "evidence")
    op.drop_column("comment_events", "reason_code")
    op.drop_column("comment_events", "reply_action")
