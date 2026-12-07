"""Store per-segment narration emotions."""

import sqlalchemy as sa
from alembic import op

revision = "0041_narration_line_emotion_segments"
down_revision = "0040_narration_line_emotion"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("narration_lines", sa.Column("emotion_segments", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("narration_lines", "emotion_segments")
