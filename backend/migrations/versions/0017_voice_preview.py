"""Persist voice auditions and their cross-process cooldown reservations."""

import sqlalchemy as sa
from alembic import op


revision = "0017_voice_preview"
down_revision = "0016_room_grant_revision"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "voice_previews",
        sa.Column("voice_profile_id", sa.String(36), sa.ForeignKey("voice_profiles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("attempt_id", sa.String(36), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cache_key", sa.String(64)),
        sa.Column("wav", sa.LargeBinary()),
        sa.Column("sha256", sa.String(64)),
        sa.Column("duration_ms", sa.Integer()),
        sa.CheckConstraint("duration_ms BETWEEN 1 AND 6000", name="ck_voice_preview_duration"),
    )


def downgrade():
    op.drop_table("voice_previews")
