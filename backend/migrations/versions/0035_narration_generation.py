"""Narration to unlimited text + angle/status; add product knowledge enrichment fields."""

import sqlalchemy as sa
from alembic import op


revision = "0035_narration_generation"
down_revision = "0034_models"
branch_labels = None
depends_on = None


def upgrade():
    # 讲解话术：不限字数 + 每条绑定卖点角度 + 逐条确认状态
    with op.batch_alter_table("narration_lines") as batch:
        batch.alter_column("text", type_=sa.Text(), existing_type=sa.String(300))
        batch.add_column(sa.Column("angle", sa.String(80), nullable=True))
        batch.add_column(sa.Column("status", sa.String(16), nullable=False, server_default="draft"))
    # 商品：AI 补全核实后的结构化知识库 + 核对状态
    with op.batch_alter_table("product_facts") as batch:
        batch.add_column(sa.Column("knowledge", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("knowledge_status", sa.String(16), nullable=False, server_default="none"))


def downgrade():
    with op.batch_alter_table("product_facts") as batch:
        batch.drop_column("knowledge_status")
        batch.drop_column("knowledge")
    with op.batch_alter_table("narration_lines") as batch:
        batch.drop_column("status")
        batch.drop_column("angle")
        batch.alter_column("text", type_=sa.String(300), existing_type=sa.Text())
