"""Keep one private prewarmed audio row per FAQ."""

import sqlalchemy as sa
from alembic import op


revision = "0012_faq_audio"
down_revision = "0011_narration_window"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "faq_audio",
        sa.Column("faq_id", sa.String(36), sa.ForeignKey("faqs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("wav", sa.LargeBinary(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint("duration_ms BETWEEN 1 AND 12000", name="ck_faq_audio_duration"),
    )


def downgrade():
    op.drop_table("faq_audio")
