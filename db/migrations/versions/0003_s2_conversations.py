"""Add durable S2 conversations, turns, and LLM accounting."""

import sqlalchemy as sa
from alembic import op

revision = "0003_s2_conversations"
down_revision = "0002_s1_bookings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("handoff_reason", sa.String(500), nullable=True),
        sa.Column("processing_token", sa.Uuid(), nullable=True),
        sa.Column("processing_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("status IN ('ACTIVE', 'NEEDS_HUMAN')", name="ck_conversations_status"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_conversations_tenant_customer",
        ),
        sa.UniqueConstraint(
            "tenant_id", "customer_id", "id", name="uq_conversations_tenant_customer_id"
        ),
    )
    op.create_index(
        "ix_conversations_tenant_customer_status",
        "conversations",
        ["tenant_id", "customer_id", "status"],
    )
    op.add_column("actions", sa.Column("conversation_id", sa.Uuid(), nullable=True))
    op.add_column("actions", sa.Column("conversation_version", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_actions_tenant_customer_conversation",
        "actions",
        "conversations",
        ["tenant_id", "customer_id", "conversation_id"],
        ["tenant_id", "customer_id", "id"],
    )
    op.create_table(
        "conversation_turns",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("user_text", sa.String(2000), nullable=False),
        sa.Column("assistant_text", sa.String(2000), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("conversation_version", sa.Integer(), nullable=False),
        sa.Column("action_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('PROCESSING', 'COMPLETED', 'FAILED')", name="ck_conversation_turns_status"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.customer_id", "conversations.id"],
            name="fk_conversation_turns_tenant_customer_conversation",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id", "action_id"],
            ["actions.tenant_id", "actions.customer_id", "actions.id"],
            name="fk_conversation_turns_tenant_customer_action",
        ),
        sa.UniqueConstraint("conversation_id", "idempotency_key", name="uq_conversation_turns_key"),
    )
    op.create_index(
        "ix_conversation_turns_conversation_created",
        "conversation_turns",
        ["conversation_id", "created_at", "id"],
    )
    op.create_table(
        "llm_budgets",
        sa.Column("id", sa.String(50), primary_key=True),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.Column("reserved_micro_usd", sa.BigInteger(), nullable=False),
    )
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("reasoning", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reserved_micro_usd", sa.BigInteger(), nullable=False),
        sa.Column("actual_micro_usd", sa.BigInteger(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("llm_calls")
    op.drop_table("llm_budgets")
    op.drop_index("ix_conversation_turns_conversation_created", table_name="conversation_turns")
    op.drop_table("conversation_turns")
    op.drop_constraint("fk_actions_tenant_customer_conversation", "actions", type_="foreignkey")
    op.drop_column("actions", "conversation_version")
    op.drop_column("actions", "conversation_id")
    op.drop_index("ix_conversations_tenant_customer_status", table_name="conversations")
    op.drop_table("conversations")
