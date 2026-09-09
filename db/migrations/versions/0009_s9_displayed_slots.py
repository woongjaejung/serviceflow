"""Retain the exact server-rendered slot list on each conversation turn."""

import sqlalchemy as sa
from alembic import op

revision = "0009_s9_displayed_slots"
down_revision = "0008_s5_trace_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversation_turns", sa.Column("displayed_slots", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("conversation_turns", "displayed_slots")
