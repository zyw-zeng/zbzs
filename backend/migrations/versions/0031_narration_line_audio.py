"""Add narration line audio cache."""

import sqlalchemy as sa
from alembic import op


revision = "0031_narration_line_audio"
down_revision = "0030_narration_lines"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "narration_line_audio",
        sa.Column("line_id", sa.String(36), sa.ForeignKey("narration_lines.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("wav", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint("duration_ms BETWEEN 1 AND 4200", name="ck_narration_line_audio_duration"),
    )


def downgrade():
    op.drop_table("narration_line_audio")
