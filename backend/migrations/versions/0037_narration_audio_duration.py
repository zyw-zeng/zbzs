"""Align narration audio duration limit with the 12s TTS cap for long narration segments."""

import sqlalchemy as sa
from alembic import op


revision = "0037_narration_audio_duration"
down_revision = "0036_narration_segment"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("narration_audio") as batch:
        batch.drop_constraint("ck_narration_audio_duration", type_="check")
        batch.create_check_constraint("ck_narration_audio_duration", "duration_ms BETWEEN 1 AND 12000")
    with op.batch_alter_table("narration_line_audio") as batch:
        batch.drop_constraint("ck_narration_line_audio_duration", type_="check")
        batch.create_check_constraint("ck_narration_line_audio_duration", "duration_ms BETWEEN 1 AND 12000")


def downgrade():
    with op.batch_alter_table("narration_audio") as batch:
        batch.drop_constraint("ck_narration_audio_duration", type_="check")
        batch.create_check_constraint("ck_narration_audio_duration", "duration_ms BETWEEN 1 AND 4200")
    with op.batch_alter_table("narration_line_audio") as batch:
        batch.drop_constraint("ck_narration_line_audio_duration", type_="check")
        batch.create_check_constraint("ck_narration_line_audio_duration", "duration_ms BETWEEN 1 AND 4200")
