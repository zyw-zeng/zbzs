"""Rename workflows to models: app_id -> model, add provider, rebind workspace_models."""

import sqlalchemy as sa
from alembic import op


revision = "0034_models"
down_revision = "0033_provider_configs"
branch_labels = None
depends_on = None


def upgrade():
    op.rename_table("workflows", "models")
    op.rename_table("workspace_workflows", "workspace_models")
    with op.batch_alter_table("models") as batch:
        batch.alter_column("app_id", new_column_name="model")
        batch.add_column(sa.Column("provider", sa.String(24), nullable=False, server_default="bailian"))
    with op.batch_alter_table("workspace_models") as batch:
        batch.alter_column("workflow_id", new_column_name="model_id")
    # 讲解话术从短句(≤28字)改为完整直播话术(80-150字)，扩容 text 列
    with op.batch_alter_table("narration_lines") as batch:
        batch.alter_column("text", type_=sa.String(300), existing_type=sa.String(56))


def downgrade():
    with op.batch_alter_table("narration_lines") as batch:
        batch.alter_column("text", type_=sa.String(56), existing_type=sa.String(300))
    with op.batch_alter_table("models") as batch:
        batch.drop_column("provider")
        batch.alter_column("model", new_column_name="app_id")
    with op.batch_alter_table("workspace_models") as batch:
        batch.alter_column("model_id", new_column_name="workflow_id")
    op.rename_table("models", "workflows")
    op.rename_table("workspace_models", "workspace_workflows")
