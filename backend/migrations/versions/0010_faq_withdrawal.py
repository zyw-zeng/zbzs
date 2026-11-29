"""Fence old FAQ replies when a publication is explicitly withdrawn."""

import sqlalchemy as sa
from alembic import op

revision = "0010_faq_withdrawal"
down_revision = "0009_delivery_trace"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("faqs", sa.Column("publication_epoch", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    op.drop_column("faqs", "publication_epoch")
