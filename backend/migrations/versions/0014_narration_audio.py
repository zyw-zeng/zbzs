"""Keep one private prewarmed audio row per published narration position."""

import sqlalchemy as sa
from alembic import op


revision = "0014_narration_audio"
down_revision = "0013_device_transfer"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "narration_audio",
        sa.Column("script_id", sa.String(36), sa.ForeignKey("narration_scripts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("wav", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint("duration_ms BETWEEN 1 AND 4200", name="ck_narration_audio_duration"),
        sa.CheckConstraint("position BETWEEN 0 AND 29", name="ck_narration_audio_position"),
    )


def downgrade():
    op.drop_table("narration_audio")
