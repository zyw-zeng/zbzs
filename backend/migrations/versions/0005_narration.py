"""Add one narration script per room and immutable publication snapshots."""

from alembic import op
import sqlalchemy as sa


revision = "0005_narration"
down_revision = "0004_reply_decisions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "narration_scripts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("room_id", sa.String(36), sa.ForeignKey("live_rooms.id"), nullable=False),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("published_revision", sa.Integer()),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("representation_revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "room_id", name="uq_narration_script_room"),
        sa.CheckConstraint("interval_seconds BETWEEN 0 AND 3600", name="ck_narration_script_interval"),
    )
    op.create_table(
        "narration_versions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("script_id", sa.String(36), sa.ForeignKey("narration_scripts.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("room_id", sa.String(36), sa.ForeignKey("live_rooms.id"), nullable=False),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("script_id", "revision", name="uq_narration_version_revision"),
        sa.CheckConstraint("interval_seconds BETWEEN 0 AND 3600", name="ck_narration_version_interval"),
    )


def downgrade():
    op.drop_table("narration_versions")
    op.drop_table("narration_scripts")
