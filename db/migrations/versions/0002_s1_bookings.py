"""Add S1 tenant-scoped booking and confirmation records."""

import sqlalchemy as sa
from alembic import op

revision = "0002_s1_bookings"
down_revision = "0001_dev_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
    )
    op.create_table(
        "customers",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_customers_tenant"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_customers_tenant_id"),
    )
    op.create_table(
        "memberships",
        sa.Column("subject", sa.String(200), primary_key=True, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_memberships_tenant_customer",
        ),
    )
    op.create_table(
        "assets",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("purchased_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_assets_tenant_customer",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_assets_tenant_id"),
        sa.UniqueConstraint("tenant_id", "customer_id", "id", name="uq_assets_tenant_customer_id"),
    )
    op.create_table(
        "slots",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_slots_tenant"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_slots_tenant_id"),
    )
    op.create_table(
        "bookings",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("slot_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint("status IN ('ACTIVE', 'CANCELLED')", name="ck_bookings_status"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_bookings_tenant_customer",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id", "asset_id"],
            ["assets.tenant_id", "assets.customer_id", "assets.id"],
            name="fk_bookings_tenant_customer_asset",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "slot_id"],
            ["slots.tenant_id", "slots.id"],
            name="fk_bookings_tenant_slot",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_bookings_tenant_id"),
    )
    op.create_index(
        "uq_bookings_active_tenant_slot",
        "bookings",
        ["tenant_id", "slot_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )
    op.create_index(
        "uq_bookings_active_tenant_asset",
        "bookings",
        ["tenant_id", "asset_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )
    op.create_table(
        "actions",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("policy_version", sa.String(50), nullable=False),
        sa.Column("asset_version", sa.Integer(), nullable=False),
        sa.Column("booking_version", sa.Integer(), nullable=True),
        sa.Column("slot_version", sa.Integer(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "kind IN ('BOOKING_CREATE', 'BOOKING_CHANGE', 'BOOKING_CANCEL')", name="ck_actions_kind"
        ),
        sa.CheckConstraint(
            "status IN ('NEEDS_CONFIRMATION', 'SUCCEEDED')", name="ck_actions_status"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_actions_tenant_customer",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_actions_tenant_id"),
        sa.UniqueConstraint("tenant_id", "customer_id", "id", name="uq_actions_tenant_customer_id"),
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_actions_tenant_idempotency_key"
        ),
    )
    op.create_table(
        "confirmations",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id", "action_id"],
            ["actions.tenant_id", "actions.customer_id", "actions.id"],
            name="fk_confirmations_tenant_customer_action",
        ),
        sa.UniqueConstraint("action_id", name="uq_confirmations_action_id"),
    )
    op.create_table(
        "replacement_records",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("part", sa.String(200), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'EXECUTING', 'UNKNOWN_EXTERNAL_RESULT', 'SUCCEEDED', 'FAILED')",
            name="ck_replacement_records_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_replacement_records_tenant_customer",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id", "asset_id"],
            ["assets.tenant_id", "assets.customer_id", "assets.id"],
            name="fk_replacement_records_tenant_customer_asset",
        ),
    )


def downgrade() -> None:
    op.drop_table("replacement_records")
    op.drop_table("confirmations")
    op.drop_table("actions")
    op.drop_index("uq_bookings_active_tenant_asset", table_name="bookings")
    op.drop_index("uq_bookings_active_tenant_slot", table_name="bookings")
    op.drop_table("bookings")
    op.drop_table("slots")
    op.drop_table("assets")
    op.drop_table("memberships")
    op.drop_table("customers")
    op.drop_table("tenants")
