"""Add narration lines generated from product facts."""

import sqlalchemy as sa
from alembic import op


revision = "0030_narration_lines"
down_revision = "0029_fallback_used_at"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "narration_lines",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("fact_id", sa.String(36), sa.ForeignKey("product_facts.id"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("text", sa.String(56), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "fact_id", "position", name="uq_narration_line_position"),
    )


def downgrade():
    op.drop_table("narration_lines")
