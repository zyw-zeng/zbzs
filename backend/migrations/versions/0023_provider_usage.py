"""Persist optional workspace provider limits and daily attempt counts."""

import sqlalchemy as sa
from alembic import op


revision = "0023_provider_usage"
down_revision = "0022_ops_alerts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workspace_provider_limits",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("minimax_limit", sa.Integer(), nullable=True),
        sa.Column("deepseek_limit", sa.Integer(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint("minimax_limit BETWEEN 0 AND 2147483647", name="ck_provider_limits_minimax"),
        sa.CheckConstraint("deepseek_limit BETWEEN 0 AND 2147483647", name="ck_provider_limits_deepseek"),
        sa.CheckConstraint("revision >= 1", name="ck_provider_limits_revision"),
    )
    op.create_table(
        "workspace_provider_usage",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("provider", sa.String(12), primary_key=True),
        sa.Column("business_day", sa.Date(), primary_key=True),
        sa.Column("used", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("provider IN ('minimax', 'deepseek')", name="ck_provider_usage_provider"),
        sa.CheckConstraint("used >= 1", name="ck_provider_usage_used"),
    )


def downgrade():
    op.drop_table("workspace_provider_usage")
    op.drop_table("workspace_provider_limits")
