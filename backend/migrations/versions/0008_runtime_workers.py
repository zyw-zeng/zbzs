"""Keep worker process heartbeat and graceful termination timestamps."""

import sqlalchemy as sa
from alembic import op

revision = "0008_runtime_workers"
down_revision = "0007_model_decisions"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "runtime_workers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
        sa.Column("tts_configured", sa.Boolean(), nullable=False),
        sa.Column("model_configured", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_runtime_workers_seen_at", "runtime_workers", ["seen_at"])


def downgrade():
    op.drop_index("ix_runtime_workers_seen_at", table_name="runtime_workers")
    op.drop_table("runtime_workers")
