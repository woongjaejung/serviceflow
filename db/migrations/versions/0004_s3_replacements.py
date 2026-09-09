"""Add durable replacement inventory and outbox records."""

import sqlalchemy as sa
from alembic import op

revision = "0004_s3_replacements"
down_revision = "0003_s2_conversations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_actions_kind", "actions", type_="check")
    op.drop_constraint("ck_actions_status", "actions", type_="check")
    op.create_check_constraint(
        "ck_actions_kind",
        "actions",
        "kind IN ('BOOKING_CREATE', 'BOOKING_CHANGE', 'BOOKING_CANCEL', 'PART_REPLACEMENT')",
    )
    op.create_check_constraint(
        "ck_actions_status",
        "actions",
        "status IN ('NEEDS_CONFIRMATION', 'QUEUED', 'EXECUTING', "
        "'UNKNOWN_EXTERNAL_RESULT', 'SUCCEEDED', 'FAILED', 'NEEDS_HUMAN')",
    )
    op.drop_constraint("ck_replacement_records_status", "replacement_records", type_="check")
    op.add_column("replacement_records", sa.Column("action_id", sa.Uuid(), nullable=True))
    op.add_column("replacement_records", sa.Column("destination", sa.String(30), nullable=True))
    op.add_column("replacement_records", sa.Column("external_id", sa.String(200), nullable=True))
    op.create_unique_constraint(
        "uq_replacement_records_action_id", "replacement_records", ["action_id"]
    )
    op.create_foreign_key(
        "fk_replacement_records_tenant_customer_action",
        "replacement_records",
        "actions",
        ["tenant_id", "customer_id", "action_id"],
        ["tenant_id", "customer_id", "id"],
    )
    op.create_check_constraint(
        "ck_replacement_records_status",
        "replacement_records",
        "status IN ('QUEUED', 'EXECUTING', 'UNKNOWN_EXTERNAL_RESULT', 'SUCCEEDED', "
        "'FAILED', 'NEEDS_HUMAN')",
    )
    op.create_table(
        "inventory",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("part", sa.String(20), primary_key=True, nullable=False),
        sa.Column("available", sa.Integer(), nullable=False),
        sa.Column("reserved", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_inventory_tenant"),
        sa.CheckConstraint("part IN ('filter', 'motor')", name="ck_inventory_part"),
        sa.CheckConstraint("available >= 0", name="ck_inventory_available_nonnegative"),
        sa.CheckConstraint("reserved >= 0", name="ck_inventory_reserved_nonnegative"),
    )
    op.create_table(
        "outbox_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("replacement_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id", "action_id"],
            ["actions.tenant_id", "actions.customer_id", "actions.id"],
            name="fk_outbox_jobs_tenant_customer_action",
        ),
        sa.ForeignKeyConstraint(
            ["replacement_id"],
            ["replacement_records.id"],
            name="fk_outbox_jobs_replacement",
        ),
        sa.UniqueConstraint("action_id", name="uq_outbox_jobs_action_id"),
        sa.CheckConstraint(
            "status IN ('READY', 'RUNNING', 'DONE', 'NEEDS_HUMAN')", name="ck_outbox_jobs_status"
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_outbox_jobs_attempts_nonnegative"),
    )
    op.create_index("ix_outbox_jobs_ready", "outbox_jobs", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_outbox_jobs_ready", table_name="outbox_jobs")
    op.drop_table("outbox_jobs")
    op.drop_table("inventory")
    op.drop_constraint("ck_replacement_records_status", "replacement_records", type_="check")
    op.drop_constraint(
        "fk_replacement_records_tenant_customer_action", "replacement_records", type_="foreignkey"
    )
    op.drop_constraint("uq_replacement_records_action_id", "replacement_records", type_="unique")
    op.drop_column("replacement_records", "external_id")
    op.drop_column("replacement_records", "destination")
    op.drop_column("replacement_records", "action_id")
    op.create_check_constraint(
        "ck_replacement_records_status",
        "replacement_records",
        "status IN ('QUEUED', 'EXECUTING', 'UNKNOWN_EXTERNAL_RESULT', 'SUCCEEDED', 'FAILED')",
    )
    op.drop_constraint("ck_actions_status", "actions", type_="check")
    op.drop_constraint("ck_actions_kind", "actions", type_="check")
    op.create_check_constraint(
        "ck_actions_kind",
        "actions",
        "kind IN ('BOOKING_CREATE', 'BOOKING_CHANGE', 'BOOKING_CANCEL')",
    )
    op.create_check_constraint(
        "ck_actions_status", "actions", "status IN ('NEEDS_CONFIRMATION', 'SUCCEEDED')"
    )
