"""Store the selected narration emotion for TTS synthesis."""

import sqlalchemy as sa
from alembic import op

revision = "0040_narration_line_emotion"
down_revision = "0039_narration_line_audio_segment"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("narration_lines", sa.Column("emotion", sa.String(24), nullable=True))


def downgrade():
    op.drop_column("narration_lines", "emotion")
