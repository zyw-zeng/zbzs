"""Simplify product facts to {product, fact} (drop topic/keywords/answer)."""

import sqlalchemy as sa
from alembic import op


revision = "0032_product_fact_simplify"
down_revision = "0031_narration_line_audio"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("product_facts") as batch:
        batch.drop_constraint("ck_product_facts_answer_length", type_="check")
        batch.drop_column("topic")
        batch.drop_column("keywords")
        batch.drop_column("answer")
        batch.add_column(sa.Column("fact", sa.String(200), nullable=False, server_default=""))
    with op.batch_alter_table("product_fact_versions") as batch:
        batch.drop_constraint("ck_product_fact_versions_answer_length", type_="check")
        batch.drop_column("topic")
        batch.drop_column("keywords")
        batch.drop_column("answer")
        batch.add_column(sa.Column("fact", sa.String(200), nullable=False, server_default=""))


def downgrade():
    with op.batch_alter_table("product_facts") as batch:
        batch.drop_column("fact")
        batch.add_column(sa.Column("topic", sa.String(80), nullable=False, server_default=""))
        batch.add_column(sa.Column("keywords", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("answer", sa.String(56), nullable=False, server_default=""))
    with op.batch_alter_table("product_fact_versions") as batch:
        batch.drop_column("fact")
        batch.add_column(sa.Column("topic", sa.String(80), nullable=False, server_default=""))
        batch.add_column(sa.Column("keywords", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("answer", sa.String(56), nullable=False, server_default=""))
