"""Create synthetic P0 records. No customer or booking data yet."""

import sqlalchemy as sa
from alembic import op

revision = "0001_dev_records"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dev_records",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("note", sa.String(500), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("char_length(btrim(note)) BETWEEN 1 AND 500", name="ck_dev_note_length"),
    )


def downgrade() -> None:
    op.drop_table("dev_records")
