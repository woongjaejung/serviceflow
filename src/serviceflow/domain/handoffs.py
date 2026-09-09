"""Staff-only handoff queue.  It never changes a customer's requested work."""

from collections.abc import Callable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from serviceflow.db.handoff_models import HandoffCase, HandoffEvent
from serviceflow.db.models import (
    Asset,
    Booking,
    Conversation,
    ConversationTurn,
    Customer,
    ReplacementRecord,
    Slot,
)
from serviceflow.domain import actions
from serviceflow.domain.contracts import DomainError

Clock = datetime | Callable[[], datetime]


def _now(now: Clock) -> datetime:
    return now() if callable(now) else now


def _staff_id(staff: Any) -> UUID:
    if getattr(staff, "role", None) != "agent" or not getattr(staff, "enabled", False):
        raise DomainError("forbidden", "Staff access is required", 403)
    return cast(UUID, staff.id)


def _lock_case(session: Session, staff: Any, case_id: UUID) -> HandoffCase:
    actions._lock_tenant(session, staff.tenant_id)
    case = session.scalar(
        select(HandoffCase)
        .where(HandoffCase.id == case_id, HandoffCase.tenant_id == staff.tenant_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if case is None:
        raise DomainError("not_found", "Handoff case not found", 404)
    return case


def _require_version(case: HandoffCase, version: int) -> None:
    if case.version != version:
        raise DomainError("handoff_conflict", "Handoff case has changed", 409)


def _event(
    session: Session,
    case: HandoffCase,
    actor_id: UUID | None,
    event: str,
    note: str | None,
    now: datetime,
) -> None:
    session.add(
        HandoffEvent(case_id=case.id, actor_id=actor_id, event=event, note=note, created_at=now)
    )


def ensure_handoff_case(
    session: Session, tenant_id: UUID, customer_id: UUID, customer_statement: str, now: Clock
) -> HandoffCase:
    """Find or create the one active case while the caller already holds the tenant lock."""
    current_now = _now(now)
    statement = customer_statement.strip()[:500]
    if not statement:
        statement = "Customer requested support handoff."
    case = session.scalar(
        select(HandoffCase)
        .where(
            HandoffCase.tenant_id == tenant_id,
            HandoffCase.customer_id == customer_id,
            HandoffCase.status.in_(("OPEN", "ASSIGNED")),
        )
        .with_for_update()
    )
    if case is not None:
        return case
    try:
        with session.begin_nested():
            case = HandoffCase(
                tenant_id=tenant_id,
                customer_id=customer_id,
                status="OPEN",
                version=1,
                customer_statement=statement,
                created_at=current_now,
            )
            session.add(case)
            session.flush()
            _event(session, case, None, "OPEN", statement, current_now)
        return case
    except IntegrityError:
        case = session.scalar(
            select(HandoffCase)
            .where(
                HandoffCase.tenant_id == tenant_id,
                HandoffCase.customer_id == customer_id,
                HandoffCase.status.in_(("OPEN", "ASSIGNED")),
            )
            .with_for_update()
        )
        if case is None:
            raise
        return case


def _server_facts(session: Session, case: HandoffCase) -> dict[str, list[dict[str, Any]]]:
    bookings = session.execute(
        select(Booking, Asset.name, Slot.starts_at)
        .join(Asset, (Asset.id == Booking.asset_id) & (Asset.tenant_id == Booking.tenant_id))
        .join(Slot, (Slot.id == Booking.slot_id) & (Slot.tenant_id == Booking.tenant_id))
        .where(Booking.tenant_id == case.tenant_id, Booking.customer_id == case.customer_id)
        .order_by(Booking.id)
        .limit(10)
    )
    replacements = session.execute(
        select(ReplacementRecord)
        .where(
            ReplacementRecord.tenant_id == case.tenant_id,
            ReplacementRecord.customer_id == case.customer_id,
        )
        .order_by(ReplacementRecord.id)
        .limit(10)
    )
    return {
        "bookings": [
            {
                "id": str(booking.id),
                "status": booking.status,
                "asset_name": name,
                "starts_at": starts_at,
            }
            for booking, name, starts_at in bookings
        ],
        "replacements": [
            {
                "id": str(row.id),
                "status": row.status,
                "part": row.part,
                "external_id": row.external_id,
            }
            for (row,) in replacements
        ],
    }


def case_view(session: Session, staff: Any, case: HandoffCase, *, detail: bool) -> dict[str, Any]:
    _staff_id(staff)
    if case.tenant_id != staff.tenant_id:
        raise DomainError("not_found", "Handoff case not found", 404)
    result: dict[str, Any] = {
        "id": str(case.id),
        "customer_id": str(case.customer_id),
        "status": case.status,
        "assigned_to": str(case.assigned_to) if case.assigned_to else None,
        "version": case.version,
        "customer_statement": case.customer_statement,
        "created_at": case.created_at,
        "resolved_at": case.resolved_at,
    }
    customer_name = session.scalar(
        select(Customer.name).where(
            Customer.id == case.customer_id, Customer.tenant_id == case.tenant_id
        )
    )
    result["customer_name"] = customer_name
    if detail:
        result["resolution_note"] = case.resolution_note
        result["server_facts"] = _server_facts(session, case)
        events = list(
            session.scalars(
                select(HandoffEvent)
                .where(HandoffEvent.case_id == case.id)
                .order_by(HandoffEvent.created_at, HandoffEvent.id)
            )
        )
        result["events"] = [
            {
                "id": str(event.id),
                "event": event.event,
                "actor_id": str(event.actor_id) if event.actor_id else None,
                "note": event.note,
                "created_at": event.created_at,
            }
            for event in events
        ]
    return result


def list_cases(session: Session, staff: Any) -> list[HandoffCase]:
    _staff_id(staff)
    return list(
        session.scalars(
            select(HandoffCase)
            .where(
                HandoffCase.tenant_id == staff.tenant_id,
                HandoffCase.status.in_(("OPEN", "ASSIGNED")),
            )
            .order_by(HandoffCase.created_at, HandoffCase.id)
        )
    )


def get_case(session: Session, staff: Any, case_id: UUID) -> HandoffCase:
    _staff_id(staff)
    case = session.scalar(
        select(HandoffCase).where(
            HandoffCase.id == case_id, HandoffCase.tenant_id == staff.tenant_id
        )
    )
    if case is None:
        raise DomainError("not_found", "Handoff case not found", 404)
    return case


def claim(session: Session, staff: Any, case_id: UUID, version: int, now: Clock) -> HandoffCase:
    staff_id = _staff_id(staff)
    case = _lock_case(session, staff, case_id)
    _require_version(case, version)
    if case.status == "RESOLVED":
        raise DomainError("handoff_conflict", "Handoff case is already resolved", 409)
    if case.assigned_to not in (None, staff_id):
        raise DomainError(
            "handoff_conflict", "Handoff case is assigned to another staff member", 409
        )
    if case.assigned_to is None:
        case.assigned_to = staff_id
        case.status = "ASSIGNED"
        case.version += 1
        _event(session, case, staff_id, "CLAIMED", None, _now(now))
    return case


def resolve(
    session: Session, staff: Any, case_id: UUID, version: int, note: str, now: Clock
) -> HandoffCase:
    staff_id = _staff_id(staff)
    case = _lock_case(session, staff, case_id)
    _require_version(case, version)
    if case.status != "ASSIGNED" or case.assigned_to != staff_id:
        raise DomainError(
            "handoff_forbidden", "Only the assigned staff member can resolve this case", 403
        )
    current_now = _now(now)
    case.status = "RESOLVED"
    case.resolution_note = note.strip()[:1000]
    case.resolved_at = current_now
    case.version += 1
    _event(session, case, staff_id, "RESOLVED", case.resolution_note, current_now)
    conversations = list(
        session.scalars(
            select(Conversation)
            .where(
                Conversation.tenant_id == case.tenant_id,
                Conversation.customer_id == case.customer_id,
            )
            .with_for_update()
        )
    )
    for conversation in conversations:
        conversation.version += 1
        conversation.status = "ACTIVE"
        conversation.processing_token = None
        conversation.processing_until = None
        processing = session.scalars(
            select(ConversationTurn).where(
                ConversationTurn.conversation_id == conversation.id,
                ConversationTurn.status == "PROCESSING",
            )
        )
        for turn in processing:
            turn.status = "FAILED"
            turn.assistant_text = "상담원 인계가 종료되어 이전 AI 응답은 적용하지 않았습니다."
    return case


def backfill_existing_handoffs(session: Session, now: Clock) -> int:
    """Create queue records for S2 conversations paused before S4 was introduced."""
    current_now = _now(now)
    rows = list(
        session.execute(
            select(Conversation.tenant_id, Conversation.customer_id, Conversation.handoff_reason)
            .where(Conversation.status == "NEEDS_HUMAN")
            .distinct()
            .order_by(Conversation.tenant_id, Conversation.customer_id)
        )
    )
    created = 0
    for tenant_id, customer_id, reason in rows:
        # Match the live handoff path's serialization before looking up or inserting a case.
        actions._lock_tenant(session, tenant_id)
        # A staff member may have resolved the case since the initial snapshot.
        still_paused = session.scalar(
            select(Conversation.id)
            .where(
                Conversation.tenant_id == tenant_id,
                Conversation.customer_id == customer_id,
                Conversation.status == "NEEDS_HUMAN",
            )
            .limit(1)
        )
        if still_paused is None:
            continue
        before = session.scalar(
            select(HandoffCase.id).where(
                HandoffCase.tenant_id == tenant_id,
                HandoffCase.customer_id == customer_id,
                HandoffCase.status.in_(("OPEN", "ASSIGNED")),
            )
        )
        ensure_handoff_case(
            session, tenant_id, customer_id, reason or "Existing paused conversation.", current_now
        )
        if before is None:
            created += 1
    return created
