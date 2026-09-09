import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.db.models import Action, Asset, Booking, Confirmation, Conversation, Slot, Tenant
from serviceflow.domain.contracts import ActionRequest, Actor, DomainError
from serviceflow.domain.policies import POLICY_VERSION

BOOKING_KINDS = {"BOOKING_CREATE", "BOOKING_CHANGE", "BOOKING_CANCEL"}


def _canonical_hash(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def _request_payload(request: ActionRequest) -> dict[str, str | None]:
    return {
        "asset_id": str(request.asset_id),
        "booking_id": str(request.booking_id) if request.booking_id else None,
        "kind": request.kind,
        "slot_id": str(request.slot_id) if request.slot_id else None,
    }


def _confirmation_material(action: Action) -> dict[str, Any]:
    return {
        "asset_version": action.asset_version,
        "booking_version": action.booking_version,
        "customer_id": str(action.customer_id),
        "kind": action.kind,
        "payload": action.payload,
        "policy_version": action.policy_version,
        "slot_version": action.slot_version,
        "tenant_id": str(action.tenant_id),
    }


def _lock_tenant(session: Session, tenant_id: UUID) -> None:
    tenant = session.scalar(
        select(Tenant)
        .where(Tenant.id == tenant_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if tenant is None:
        raise DomainError("not_found", "Tenant not found", 404)


def _owned_asset(session: Session, actor: Actor, asset_id: UUID) -> Asset:
    asset = session.scalar(
        select(Asset)
        .where(
            Asset.id == asset_id,
            Asset.tenant_id == actor.tenant_id,
            Asset.customer_id == actor.customer_id,
        )
        .execution_options(populate_existing=True)
    )
    if asset is None:
        raise DomainError("not_found", "Asset not found", 404)
    return asset


def _slot(session: Session, actor: Actor, slot_id: UUID, now: datetime) -> Slot:
    slot = session.scalar(
        select(Slot)
        .where(Slot.id == slot_id, Slot.tenant_id == actor.tenant_id)
        .execution_options(populate_existing=True)
    )
    if slot is None:
        raise DomainError("not_found", "Slot not found", 404)
    if slot.starts_at <= now:
        raise DomainError("slot_unavailable", "Slot is not in the future", 422)
    return slot


def _owned_booking(session: Session, actor: Actor, booking_id: UUID, asset_id: UUID) -> Booking:
    booking = session.scalar(
        select(Booking)
        .where(
            Booking.id == booking_id,
            Booking.tenant_id == actor.tenant_id,
            Booking.customer_id == actor.customer_id,
            Booking.asset_id == asset_id,
        )
        .execution_options(populate_existing=True)
    )
    if booking is None:
        raise DomainError("not_found", "Booking not found", 404)
    if booking.status != "ACTIVE":
        raise DomainError("booking_conflict", "Booking is no longer active", 409)
    return booking


def _active_booking_exists(
    session: Session,
    actor: Actor,
    *,
    asset_id: UUID | None = None,
    slot_id: UUID | None = None,
    exclude_booking_id: UUID | None = None,
) -> bool:
    statement = select(Booking.id).where(
        Booking.tenant_id == actor.tenant_id, Booking.status == "ACTIVE"
    )
    if asset_id is not None:
        statement = statement.where(Booking.asset_id == asset_id)
    if slot_id is not None:
        statement = statement.where(Booking.slot_id == slot_id)
    if exclude_booking_id is not None:
        statement = statement.where(Booking.id != exclude_booking_id)
    return session.scalar(statement.limit(1)) is not None


def propose(
    session: Session,
    actor: Actor,
    request: ActionRequest,
    idempotency_key: str,
    now: datetime | Callable[[], datetime],
    *,
    confirmation_ttl_seconds: int = 600,
) -> Action:
    if request.kind not in BOOKING_KINDS:
        raise DomainError("invalid_action", "Unsupported action kind", 422)
    if not idempotency_key.strip():
        raise DomainError("invalid_idempotency_key", "Idempotency key is required", 422)
    payload = _request_payload(request)
    request_hash = _canonical_hash(payload)
    _lock_tenant(session, actor.tenant_id)
    # Evaluate time after a potentially blocking lock, never before the wait.
    now = now() if callable(now) else now
    existing = session.scalar(
        select(Action)
        .where(Action.tenant_id == actor.tenant_id, Action.idempotency_key == idempotency_key)
        .execution_options(populate_existing=True)
    )
    if existing is not None:
        if existing.customer_id == actor.customer_id and existing.request_hash == request_hash:
            return existing
        raise DomainError(
            "idempotency_conflict", "Idempotency key was used for another request", 409
        )

    asset = _owned_asset(session, actor, request.asset_id)
    booking: Booking | None = None
    slot: Slot | None = None
    if request.kind == "BOOKING_CREATE":
        if request.slot_id is None or request.booking_id is not None:
            raise DomainError("invalid_action", "Create requires a slot only", 422)
        slot = _slot(session, actor, request.slot_id, now)
        if _active_booking_exists(session, actor, asset_id=asset.id) or _active_booking_exists(
            session, actor, slot_id=slot.id
        ):
            raise DomainError(
                "booking_conflict", "Asset or slot already has an active booking", 409
            )
    elif request.kind == "BOOKING_CHANGE":
        if request.slot_id is None or request.booking_id is None:
            raise DomainError("invalid_action", "Change requires booking and slot", 422)
        booking = _owned_booking(session, actor, request.booking_id, asset.id)
        slot = _slot(session, actor, request.slot_id, now)
        if booking.slot_id == slot.id or _active_booking_exists(
            session, actor, slot_id=slot.id, exclude_booking_id=booking.id
        ):
            raise DomainError("booking_conflict", "Requested slot is unavailable", 409)
    else:
        if request.booking_id is None or request.slot_id is not None:
            raise DomainError("invalid_action", "Cancel requires a booking only", 422)
        booking = _owned_booking(session, actor, request.booking_id, asset.id)

    payload["slot_starts_at"] = slot.starts_at.isoformat() if slot is not None else None

    action = Action(
        id=uuid4(),
        tenant_id=actor.tenant_id,
        customer_id=actor.customer_id,
        kind=request.kind,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        payload=payload,
        payload_hash="",
        policy_version=POLICY_VERSION,
        asset_version=asset.version,
        booking_version=booking.version if booking else None,
        slot_version=slot.version if slot else None,
        created_at=now,
    )
    action.payload_hash = _canonical_hash(_confirmation_material(action))
    confirmation = Confirmation(
        tenant_id=actor.tenant_id,
        customer_id=actor.customer_id,
        action_id=action.id,
        payload_hash=action.payload_hash,
        expires_at=now + timedelta(seconds=confirmation_ttl_seconds),
    )
    session.add_all([action, confirmation])
    session.flush()
    return action


def get_action(session: Session, actor: Actor, action_id: UUID) -> Action:
    action = session.scalar(
        select(Action)
        .where(
            Action.id == action_id,
            Action.tenant_id == actor.tenant_id,
            Action.customer_id == actor.customer_id,
        )
        .execution_options(populate_existing=True)
    )
    if action is None:
        raise DomainError("not_found", "Action not found", 404)
    return action


def _confirmation(session: Session, action: Action, *, lock: bool = False) -> Confirmation:
    statement = (
        select(Confirmation)
        .where(
            Confirmation.action_id == action.id,
            Confirmation.tenant_id == action.tenant_id,
            Confirmation.customer_id == action.customer_id,
        )
        .execution_options(populate_existing=True)
    )
    if lock:
        statement = statement.with_for_update()
    confirmation = session.scalar(statement)
    if confirmation is None:
        raise DomainError("confirmation_conflict", "Confirmation not found", 409)
    return confirmation


def _require_confirmation_binding(
    action: Action, confirmation: Confirmation, confirmation_id: UUID, payload_hash: str
) -> None:
    if confirmation.id != confirmation_id:
        raise DomainError("confirmation_conflict", "Confirmation does not match action", 409)
    computed_hash = _canonical_hash(_confirmation_material(action))
    if (
        payload_hash != action.payload_hash
        or confirmation.payload_hash != action.payload_hash
        or computed_hash != action.payload_hash
    ):
        raise DomainError("confirmation_conflict", "Confirmation payload no longer matches", 409)


def _require_current_conversation_action(session: Session, action: Action) -> None:
    """Prevent AI-created confirmations after a new turn or a human handoff.

    S1 actions have no conversation binding and retain their existing behavior.
    A successful replay is handled by ``confirm`` before this guard.
    """
    if action.conversation_id is None and action.conversation_version is None:
        return
    if action.conversation_id is None or action.conversation_version is None:
        raise DomainError("confirmation_conflict", "Conversation action binding is invalid", 409)
    conversation = session.scalar(
        select(Conversation).where(
            Conversation.id == action.conversation_id,
            Conversation.tenant_id == action.tenant_id,
            Conversation.customer_id == action.customer_id,
        )
    )
    if (
        conversation is None
        or conversation.status != "ACTIVE"
        or conversation.version != action.conversation_version
    ):
        raise DomainError("confirmation_conflict", "Conversation action is no longer current", 409)


def confirm(
    session: Session,
    actor: Actor,
    action_id: UUID,
    confirmation_id: UUID,
    payload_hash: str,
    now: datetime | Callable[[], datetime],
) -> Action:
    # S3 has the same confirmation binding but commits stock and an outbox job
    # instead of completing a local booking.  Keep S1's path below unchanged.
    _lock_tenant(session, actor.tenant_id)
    if (action := get_action(session, actor, action_id)).kind == "PART_REPLACEMENT":
        from serviceflow.domain import replacements

        return replacements.confirm(session, actor, action_id, confirmation_id, payload_hash, now)
    # Evaluate time after a potentially blocking lock, never before the wait.
    now = now() if callable(now) else now
    action = get_action(session, actor, action_id)
    locked_action = session.scalar(
        select(Action)
        .where(Action.id == action.id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    assert locked_action is not None
    action = locked_action
    confirmation = _confirmation(session, action, lock=True)
    _require_confirmation_binding(action, confirmation, confirmation_id, payload_hash)
    if action.status == "SUCCEEDED":
        return action
    _require_current_conversation_action(session, action)
    if now >= confirmation.expires_at:
        raise DomainError("confirmation_expired", "Confirmation has expired", 410)
    if action.policy_version != POLICY_VERSION:
        raise DomainError("confirmation_conflict", "Policy version changed", 409)

    asset_id = UUID(str(action.payload["asset_id"]))
    asset = _owned_asset(session, actor, asset_id)
    if asset.version != action.asset_version:
        raise DomainError("confirmation_conflict", "Asset version changed", 409)
    booking_id = action.payload["booking_id"]
    slot_id = action.payload["slot_id"]
    booking: Booking | None = None
    slot: Slot | None = None
    if booking_id is not None:
        booking = _owned_booking(session, actor, UUID(str(booking_id)), asset.id)
        if booking.version != action.booking_version:
            raise DomainError("confirmation_conflict", "Booking version changed", 409)
    if slot_id is not None:
        slot = _slot(session, actor, UUID(str(slot_id)), now)
        if slot.version != action.slot_version:
            raise DomainError("confirmation_conflict", "Slot version changed", 409)
        if slot.starts_at.isoformat() != action.payload["slot_starts_at"]:
            raise DomainError("confirmation_conflict", "Slot time changed", 409)

    if action.kind == "BOOKING_CREATE":
        assert slot is not None
        if _active_booking_exists(session, actor, asset_id=asset.id) or _active_booking_exists(
            session, actor, slot_id=slot.id
        ):
            raise DomainError(
                "booking_conflict", "Asset or slot already has an active booking", 409
            )
        booking = Booking(
            tenant_id=actor.tenant_id,
            customer_id=actor.customer_id,
            asset_id=asset.id,
            slot_id=slot.id,
            status="ACTIVE",
        )
        session.add(booking)
    elif action.kind == "BOOKING_CHANGE":
        assert booking is not None and slot is not None
        if _active_booking_exists(session, actor, slot_id=slot.id, exclude_booking_id=booking.id):
            raise DomainError("booking_conflict", "Requested slot is unavailable", 409)
        booking.slot_id = slot.id
        booking.version += 1
    else:
        assert booking is not None
        booking.status = "CANCELLED"
        booking.version += 1
    session.flush()
    action.status = "SUCCEEDED"
    action.result = {
        "asset_id": str(booking.asset_id),
        "booking_id": str(booking.id),
        "slot_id": str(booking.slot_id),
        "status": booking.status,
        "version": booking.version,
    }
    confirmation.consumed_at = now
    session.flush()
    return action


def action_view(session: Session, action: Action) -> dict[str, Any]:
    confirmation = _confirmation(session, action)
    return {
        "id": str(action.id),
        "kind": action.kind,
        "status": action.status,
        "payload": action.payload,
        "payload_hash": action.payload_hash,
        "policy_version": action.policy_version,
        "confirmation": {
            "id": str(confirmation.id),
            "expires_at": confirmation.expires_at,
            "consumed_at": confirmation.consumed_at,
        },
        "result": action.result,
    }
