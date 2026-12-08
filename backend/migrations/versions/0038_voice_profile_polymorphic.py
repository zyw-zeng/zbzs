"""Make live_settings.voice_profile_id polymorphic (VoiceProfile or VoicePool)."""

import sqlalchemy as sa
from alembic import op


revision = "0038_voice_profile_polymorphic"
down_revision = "0037_narration_audio_duration"
branch_labels = None
depends_on = None


def upgrade():
    # SQLite 不支持 ALTER TABLE DROP CONSTRAINT，重建 live_settings 去掉 voice_profile_id 外键。
    op.rename_table("live_settings", "_live_settings_old")
    op.create_table(
        "live_settings",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("default_room_id", sa.String(36), sa.ForeignKey("live_rooms.id"), nullable=True),
        sa.Column("voice_profile_id", sa.String(36), nullable=True),
        sa.Column("reply_model_mode", sa.String(12), nullable=False, server_default="off"),
        sa.Column("reply_model_epoch", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("agent_provider", sa.String(20), nullable=False, server_default="none"),
        sa.Column("agent_app_id", sa.String(100), nullable=True),
        sa.Column("agent_fallback_mode", sa.String(20), nullable=False, server_default="faq"),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute(
        "INSERT INTO live_settings (workspace_id, default_room_id, voice_profile_id, reply_model_mode, "
        "reply_model_epoch, agent_provider, agent_app_id, agent_fallback_mode, revision, updated_at) "
        "SELECT workspace_id, default_room_id, voice_profile_id, reply_model_mode, "
        "reply_model_epoch, agent_provider, agent_app_id, agent_fallback_mode, revision, updated_at "
        "FROM _live_settings_old"
    )
    op.drop_table("_live_settings_old")


def downgrade():
    # 恢复外键（多态引用无法反向恢复为单表外键，仅重建同结构表）。
    op.rename_table("live_settings", "_live_settings_old")
    op.create_table(
        "live_settings",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), primary_key=True),
        sa.Column("default_room_id", sa.String(36), sa.ForeignKey("live_rooms.id"), nullable=True),
        sa.Column("voice_profile_id", sa.String(36), sa.ForeignKey("voice_profiles.id"), nullable=True),
        sa.Column("reply_model_mode", sa.String(12), nullable=False, server_default="off"),
        sa.Column("reply_model_epoch", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("agent_provider", sa.String(20), nullable=False, server_default="none"),
        sa.Column("agent_app_id", sa.String(100), nullable=True),
        sa.Column("agent_fallback_mode", sa.String(20), nullable=False, server_default="faq"),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute(
        "INSERT INTO live_settings (workspace_id, default_room_id, voice_profile_id, reply_model_mode, "
        "reply_model_epoch, agent_provider, agent_app_id, agent_fallback_mode, revision, updated_at) "
        "SELECT workspace_id, default_room_id, voice_profile_id, reply_model_mode, "
        "reply_model_epoch, agent_provider, agent_app_id, agent_fallback_mode, revision, updated_at "
        "FROM _live_settings_old"
    )
    op.drop_table("_live_settings_old")
