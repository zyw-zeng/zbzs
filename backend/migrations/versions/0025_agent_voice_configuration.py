"""Store workspace agent and approved voice provider configuration."""

import sqlalchemy as sa
from alembic import op


revision = "0025_agent_voice_configuration"
down_revision = "0024_playback_receipt_reason"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("voice_profiles", sa.Column("provider", sa.String(24), nullable=False, server_default="minimax"))
    op.add_column("voice_profiles", sa.Column("model", sa.String(80), nullable=True))
    op.add_column("live_settings", sa.Column("agent_provider", sa.String(20), nullable=False, server_default="none"))
    op.add_column("live_settings", sa.Column("agent_app_id", sa.String(100), nullable=True))
    op.add_column("live_settings", sa.Column("agent_fallback_mode", sa.String(20), nullable=False, server_default="faq"))


def downgrade():
    op.drop_column("live_settings", "agent_fallback_mode")
    op.drop_column("live_settings", "agent_app_id")
    op.drop_column("live_settings", "agent_provider")
    op.drop_column("voice_profiles", "model")
    op.drop_column("voice_profiles", "provider")
