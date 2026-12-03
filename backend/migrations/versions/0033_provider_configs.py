"""Add provider API key configuration table."""

import sqlalchemy as sa
from alembic import op


revision = "0033_provider_configs"
down_revision = "0032_product_fact_simplify"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "provider_configs",
        sa.Column("provider", sa.String(24), primary_key=True),
        sa.Column("api_key", sa.Text(), nullable=False, server_default=""),
        sa.Column("endpoint", sa.String(300), nullable=False, server_default=""),
        sa.Column("model", sa.String(80), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("provider_configs")
