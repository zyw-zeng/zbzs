"""Add global voice pool and workspace voice assignments."""

import sqlalchemy as sa
from alembic import op


revision = "0027_voice_pool"
down_revision = "0026_workflows"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "voice_pool",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(24), nullable=False, server_default="minimax"),
        sa.Column("provider_voice_id", sa.String(100), nullable=False, unique=True),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("model", sa.String(80), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("availability_revision", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_table(
        "workspace_voice_assignments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("voice_pool_id", sa.String(36), sa.ForeignKey("voice_pool.id"), nullable=False),
        sa.UniqueConstraint("workspace_id", "voice_pool_id", name="uq_workspace_voice"),
    )


def downgrade():
    op.drop_table("workspace_voice_assignments")
    op.drop_table("voice_pool")
