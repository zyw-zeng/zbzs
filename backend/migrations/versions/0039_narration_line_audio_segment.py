"""Split narration line audio cache into per-segment rows."""

import sqlalchemy as sa
from alembic import op


revision = "0039_narration_line_audio_segment"
down_revision = "0038_voice_profile_polymorphic"
branch_labels = None
depends_on = None


def upgrade():
    # SQLite 无法直接改主键，重建表并加入 segment_index（一段一音频）。
    op.rename_table("narration_line_audio", "_narration_line_audio_old")
    op.create_table(
        "narration_line_audio",
        sa.Column("line_id", sa.String(36), sa.ForeignKey("narration_lines.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("segment_index", sa.Integer(), primary_key=True, nullable=False, server_default="0"),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("wav", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint("duration_ms BETWEEN 1 AND 12000", name="ck_narration_line_audio_duration"),
    )
    op.execute(
        "INSERT INTO narration_line_audio (line_id, segment_index, cache_key, wav, sha256, duration_ms) "
        "SELECT line_id, 0, cache_key, wav, sha256, duration_ms FROM _narration_line_audio_old"
    )
    op.drop_table("_narration_line_audio_old")


def downgrade():
    op.rename_table("narration_line_audio", "_narration_line_audio_old")
    op.create_table(
        "narration_line_audio",
        sa.Column("line_id", sa.String(36), sa.ForeignKey("narration_lines.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("wav", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint("duration_ms BETWEEN 1 AND 12000", name="ck_narration_line_audio_duration"),
    )
    op.execute(
        "INSERT INTO narration_line_audio (line_id, cache_key, wav, sha256, duration_ms) "
        "SELECT line_id, cache_key, wav, sha256, duration_ms FROM _narration_line_audio_old "
        "WHERE segment_index = 0"
    )
    op.drop_table("_narration_line_audio_old")
