"""Add approved model use and durable comment classification deadlines."""

import sqlalchemy as sa
from alembic import op

revision = "0007_model_decisions"
down_revision = "0006_narration_runtime"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("room_grants", sa.Column("allow_model", sa.Boolean(), nullable=False, server_default="0"))
    op.add_column("live_settings", sa.Column("reply_model_mode", sa.String(12), nullable=False, server_default="off"))
    op.add_column("live_settings", sa.Column("reply_model_epoch", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("comment_events", sa.Column("model_generation", sa.Integer()))
    op.add_column("comment_events", sa.Column("model_deadline", sa.DateTime(timezone=True)))
    op.add_column("comment_events", sa.Column("model_owner", sa.String(36)))
    op.add_column("comment_events", sa.Column("model_epoch", sa.Integer()))
    op.create_index("ix_comment_model_pending", "comment_events", ["decision", "model_deadline"], unique=False)


def downgrade():
    op.drop_index("ix_comment_model_pending", table_name="comment_events")
    for column in ("model_epoch", "model_owner", "model_deadline", "model_generation"):
        op.drop_column("comment_events", column)
    op.drop_column("live_settings", "reply_model_epoch")
    op.drop_column("live_settings", "reply_model_mode")
    op.drop_column("room_grants", "allow_model")
