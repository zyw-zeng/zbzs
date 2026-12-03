"""Add workspace fallback replies."""

import sqlalchemy as sa
from alembic import op


revision = "0028_fallback_replies"
down_revision = "0027_voice_pool"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "fallback_replies",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("published", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("fallback_replies")
