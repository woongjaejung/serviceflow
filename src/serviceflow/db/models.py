from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class DevRecord(Base):
    """Disposable synthetic P0 records; these are not customer bookings."""

    __tablename__ = "dev_records"
    __table_args__ = (
        CheckConstraint("char_length(btrim(note)) BETWEEN 1 AND 500", name="ck_dev_note_length"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    note: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_customers_tenant"),
        UniqueConstraint("tenant_id", "id", name="uq_customers_tenant_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_memberships_tenant_customer",
        ),
    )

    subject: Mapped[str] = mapped_column(String(200), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_assets_tenant_customer",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_assets_tenant_id"),
        UniqueConstraint("tenant_id", "customer_id", "id", name="uq_assets_tenant_customer_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    purchased_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class Slot(Base):
    __tablename__ = "slots"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_slots_tenant"),
        UniqueConstraint("tenant_id", "id", name="uq_slots_tenant_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_bookings_tenant_customer",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "asset_id"],
            ["assets.tenant_id", "assets.customer_id", "assets.id"],
            name="fk_bookings_tenant_customer_asset",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "slot_id"],
            ["slots.tenant_id", "slots.id"],
            name="fk_bookings_tenant_slot",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_bookings_tenant_id"),
        CheckConstraint("status IN ('ACTIVE', 'CANCELLED')", name="ck_bookings_status"),
        Index(
            "uq_bookings_active_tenant_slot",
            "tenant_id",
            "slot_id",
            unique=True,
            postgresql_where="status = 'ACTIVE'",
        ),
        Index(
            "uq_bookings_active_tenant_asset",
            "tenant_id",
            "asset_id",
            unique=True,
            postgresql_where="status = 'ACTIVE'",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    asset_id: Mapped[UUID] = mapped_column(nullable=False)
    slot_id: Mapped[UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class Action(Base):
    __tablename__ = "actions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_actions_tenant_customer",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.customer_id", "conversations.id"],
            name="fk_actions_tenant_customer_conversation",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_actions_tenant_id"),
        UniqueConstraint("tenant_id", "customer_id", "id", name="uq_actions_tenant_customer_id"),
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_actions_tenant_idempotency_key"),
        CheckConstraint(
            "kind IN ('BOOKING_CREATE', 'BOOKING_CHANGE', 'BOOKING_CANCEL', 'PART_REPLACEMENT')",
            name="ck_actions_kind",
        ),
        CheckConstraint(
            "status IN ('NEEDS_CONFIRMATION', 'QUEUED', 'EXECUTING', "
            "'UNKNOWN_EXTERNAL_RESULT', 'SUCCEEDED', 'FAILED', 'NEEDS_HUMAN')",
            name="ck_actions_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="NEEDS_CONFIRMATION")
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    traceparent: Mapped[str | None] = mapped_column(String(55), nullable=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(50), nullable=False)
    asset_version: Mapped[int] = mapped_column(Integer, nullable=False)
    booking_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    slot_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    conversation_id: Mapped[UUID | None] = mapped_column(nullable=True)
    conversation_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Confirmation(Base):
    __tablename__ = "confirmations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "action_id"],
            ["actions.tenant_id", "actions.customer_id", "actions.id"],
            name="fk_confirmations_tenant_customer_action",
        ),
        UniqueConstraint("action_id", name="uq_confirmations_action_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    action_id: Mapped[UUID] = mapped_column(nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReplacementRecord(Base):
    __tablename__ = "replacement_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_replacement_records_tenant_customer",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "action_id"],
            ["actions.tenant_id", "actions.customer_id", "actions.id"],
            name="fk_replacement_records_tenant_customer_action",
        ),
        UniqueConstraint("action_id", name="uq_replacement_records_action_id"),
        UniqueConstraint(
            "tenant_id", "customer_id", "id", name="uq_replacement_records_tenant_customer_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "asset_id"],
            ["assets.tenant_id", "assets.customer_id", "assets.id"],
            name="fk_replacement_records_tenant_customer_asset",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'EXECUTING', 'UNKNOWN_EXTERNAL_RESULT', 'SUCCEEDED', "
            "'FAILED', 'NEEDS_HUMAN')",
            name="ck_replacement_records_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    asset_id: Mapped[UUID] = mapped_column(nullable=False)
    action_id: Mapped[UUID | None] = mapped_column(nullable=True)
    part: Mapped[str] = mapped_column(String(200), nullable=False)
    destination: Mapped[str | None] = mapped_column(String(30), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)


class Inventory(Base):
    __tablename__ = "inventory"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"], name="fk_inventory_tenant"),
        CheckConstraint("part IN ('filter', 'motor')", name="ck_inventory_part"),
        CheckConstraint("available >= 0", name="ck_inventory_available_nonnegative"),
        CheckConstraint("reserved >= 0", name="ck_inventory_reserved_nonnegative"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    part: Mapped[str] = mapped_column(String(20), primary_key=True)
    available: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class OutboxJob(Base):
    __tablename__ = "outbox_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "action_id"],
            ["actions.tenant_id", "actions.customer_id", "actions.id"],
            name="fk_outbox_jobs_tenant_customer_action",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "replacement_id"],
            [
                "replacement_records.tenant_id",
                "replacement_records.customer_id",
                "replacement_records.id",
            ],
            name="fk_outbox_jobs_tenant_customer_replacement",
        ),
        UniqueConstraint("action_id", name="uq_outbox_jobs_action_id"),
        CheckConstraint(
            "status IN ('READY', 'RUNNING', 'DONE', 'NEEDS_HUMAN')", name="ck_outbox_jobs_status"
        ),
        CheckConstraint("attempts >= 0", name="ck_outbox_jobs_attempts_nonnegative"),
        Index("ix_outbox_jobs_ready", "status", "next_attempt_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    action_id: Mapped[UUID] = mapped_column(nullable=False)
    replacement_id: Mapped[UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="READY")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_token: Mapped[UUID | None] = mapped_column(nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_conversations_tenant_customer",
        ),
        UniqueConstraint(
            "tenant_id", "customer_id", "id", name="uq_conversations_tenant_customer_id"
        ),
        CheckConstraint("status IN ('ACTIVE', 'NEEDS_HUMAN')", name="ck_conversations_status"),
        Index("ix_conversations_tenant_customer_status", "tenant_id", "customer_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    handoff_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    processing_token: Mapped[UUID | None] = mapped_column(nullable=True)
    processing_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationTurn(Base):
    __tablename__ = "conversation_turns"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.customer_id", "conversations.id"],
            name="fk_conversation_turns_tenant_customer_conversation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "customer_id", "action_id"],
            ["actions.tenant_id", "actions.customer_id", "actions.id"],
            name="fk_conversation_turns_tenant_customer_action",
        ),
        UniqueConstraint("conversation_id", "idempotency_key", name="uq_conversation_turns_key"),
        CheckConstraint(
            "status IN ('PROCESSING', 'COMPLETED', 'FAILED')", name="ck_conversation_turns_status"
        ),
        Index("ix_conversation_turns_conversation_created", "conversation_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    conversation_id: Mapped[UUID] = mapped_column(nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    user_text: Mapped[str] = mapped_column(String(2000), nullable=False)
    assistant_text: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    displayed_slots: Mapped[list[dict[str, str]] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PROCESSING")
    conversation_version: Mapped[int] = mapped_column(Integer, nullable=False)
    action_id: Mapped[UUID | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmBudget(Base):
    __tablename__ = "llm_budgets"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved_micro_usd: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class LlmCall(Base):
    __tablename__ = "llm_calls"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    reasoning: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    reserved_micro_usd: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actual_micro_usd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
