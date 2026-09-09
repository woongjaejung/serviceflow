"""Persist safe W3C parent context across the durable outbox boundary."""

import sqlalchemy as sa
from alembic import op

revision = "0008_s5_trace_context"
down_revision = "0007_s4_handoffs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("actions", sa.Column("traceparent", sa.String(55), nullable=True))


def downgrade() -> None:
    op.drop_column("actions", "traceparent")
