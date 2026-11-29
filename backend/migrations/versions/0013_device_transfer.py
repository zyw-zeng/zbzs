"""Record scene transfers and keep the original task delivery device."""

import sqlalchemy as sa
from alembic import op


revision = "0013_device_transfer"
down_revision = "0012_faq_audio"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("live_sessions", sa.Column("transfer_ready_at", sa.DateTime(timezone=True)))
    if op.get_context().dialect.name == "sqlite":
        # A nullable inline reference avoids recreating a table with existing playback receipts.
        op.execute("ALTER TABLE playback_tasks ADD COLUMN delivery_device_id VARCHAR(36) REFERENCES live_devices (id)")
    else:
        op.add_column("playback_tasks", sa.Column("delivery_device_id", sa.String(36)))
        op.create_foreign_key("fk_playback_tasks_delivery_device_id", "playback_tasks", "live_devices",
                              ["delivery_device_id"], ["id"])

    tasks = sa.table("playback_tasks", sa.column("session_id"), sa.column("delivery_device_id"))
    scenes = sa.table("live_sessions", sa.column("id"), sa.column("device_id"))
    op.execute(tasks.update().values(delivery_device_id=sa.select(scenes.c.device_id)
                                     .where(scenes.c.id == tasks.c.session_id).scalar_subquery()))


def downgrade():
    if op.get_context().dialect.name != "sqlite":
        op.drop_constraint("fk_playback_tasks_delivery_device_id", "playback_tasks", type_="foreignkey")
    op.drop_column("playback_tasks", "delivery_device_id")
    op.drop_column("live_sessions", "transfer_ready_at")
