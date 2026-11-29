"""Add room-scoped product facts and immutable publication snapshots."""

from alembic import op
import sqlalchemy as sa


revision = "0003_knowledge"
down_revision = "0002_runtime"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "product_facts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("room_id", sa.String(36), sa.ForeignKey("live_rooms.id"), nullable=False),
        sa.Column("product", sa.String(80), nullable=False),
        sa.Column("topic", sa.String(80), nullable=False),
        sa.Column("keywords", sa.JSON(), nullable=False),
        sa.Column("answer", sa.String(56), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("published_revision", sa.Integer()),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("representation_revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(answer) BETWEEN 1 AND 56", name="ck_product_facts_answer_length"),
    )
    op.create_index("ix_product_facts_workspace_room_id", "product_facts", ["workspace_id", "room_id", "id"])
    op.create_table(
        "product_fact_versions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("fact_id", sa.String(36), sa.ForeignKey("product_facts.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("room_id", sa.String(36), sa.ForeignKey("live_rooms.id"), nullable=False),
        sa.Column("product", sa.String(80), nullable=False),
        sa.Column("topic", sa.String(80), nullable=False),
        sa.Column("keywords", sa.JSON(), nullable=False),
        sa.Column("answer", sa.String(56), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("length(answer) BETWEEN 1 AND 56", name="ck_product_fact_versions_answer_length"),
        sa.UniqueConstraint("fact_id", "revision"),
    )


def downgrade():
    op.drop_table("product_fact_versions")
    op.drop_table("product_facts")
