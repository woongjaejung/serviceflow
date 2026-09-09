"""Add staff handoff cases and their immutable audit events."""

import sqlalchemy as sa
from alembic import op

revision = "0007_s4_handoffs"
down_revision = "0006_s4_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "handoff_cases",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("assigned_to", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("customer_statement", sa.String(500), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.String(1000), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_handoff_cases_tenant_customer",
        ),
        sa.ForeignKeyConstraint(
            ["assigned_to"], ["auth_principals.id"], name="fk_handoff_cases_assignee"
        ),
        sa.CheckConstraint(
            "status IN ('OPEN', 'ASSIGNED', 'RESOLVED')", name="ck_handoff_cases_status"
        ),
    )
    op.create_index(
        "uq_handoff_cases_active_customer",
        "handoff_cases",
        ["tenant_id", "customer_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('OPEN', 'ASSIGNED')"),
    )
    op.create_index(
        "ix_handoff_cases_staff_queue", "handoff_cases", ["tenant_id", "status", "created_at"]
    )
    op.create_table(
        "handoff_events",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("event", sa.String(20), nullable=False),
        sa.Column("note", sa.String(1000), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["case_id"], ["handoff_cases.id"], name="fk_handoff_events_case"),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["auth_principals.id"], name="fk_handoff_events_actor"
        ),
        sa.CheckConstraint(
            "event IN ('OPEN', 'CLAIMED', 'RESOLVED')", name="ck_handoff_events_event"
        ),
    )
    op.create_index(
        "ix_handoff_events_case_created", "handoff_events", ["case_id", "created_at", "id"]
    )


def downgrade() -> None:
    op.drop_index("ix_handoff_events_case_created", table_name="handoff_events")
    op.drop_table("handoff_events")
    op.drop_index("ix_handoff_cases_staff_queue", table_name="handoff_cases")
    op.drop_index("uq_handoff_cases_active_customer", table_name="handoff_cases")
    op.drop_table("handoff_cases")
