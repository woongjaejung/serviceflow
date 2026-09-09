"""Durable staff handoff records, kept separate from customer conversations."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from serviceflow.db.models import Base


class HandoffCase(Base):
    __tablename__ = "handoff_cases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.id"],
            name="fk_handoff_cases_tenant_customer",
        ),
        ForeignKeyConstraint(
            ["assigned_to"], ["auth_principals.id"], name="fk_handoff_cases_assignee"
        ),
        CheckConstraint(
            "status IN ('OPEN', 'ASSIGNED', 'RESOLVED')", name="ck_handoff_cases_status"
        ),
        Index(
            "uq_handoff_cases_active_customer",
            "tenant_id",
            "customer_id",
            unique=True,
            postgresql_where="status IN ('OPEN', 'ASSIGNED')",
        ),
        Index("ix_handoff_cases_staff_queue", "tenant_id", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    customer_id: Mapped[UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="OPEN")
    assigned_to: Mapped[UUID | None] = mapped_column(nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    customer_statement: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(String(1000), nullable=True)


class HandoffEvent(Base):
    __tablename__ = "handoff_events"
    __table_args__ = (
        ForeignKeyConstraint(["case_id"], ["handoff_cases.id"], name="fk_handoff_events_case"),
        ForeignKeyConstraint(["actor_id"], ["auth_principals.id"], name="fk_handoff_events_actor"),
        CheckConstraint("event IN ('OPEN', 'CLAIMED', 'RESOLVED')", name="ck_handoff_events_event"),
        Index("ix_handoff_events_case_created", "case_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    case_id: Mapped[UUID] = mapped_column(nullable=False)
    actor_id: Mapped[UUID | None] = mapped_column(nullable=True)
    event: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
