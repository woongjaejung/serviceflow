"""Durable part-replacement proposal and approval rules."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.db.models import Action, Confirmation, Inventory, OutboxJob, ReplacementRecord
from serviceflow.domain import actions, policies
from serviceflow.domain.contracts import Actor, DomainError

PARTS = frozenset({"filter", "motor"})
DESTINATIONS = frozenset({"demo-home", "demo-office"})


def _now(value: datetime | Callable[[], datetime]) -> datetime:
    return value() if callable(value) else value


def _part(value: str) -> str:
    normalized = value.strip().lower()
    if normalized not in PARTS:
        raise DomainError("invalid_part", "Part must be filter or motor", 422)
    return normalized


def _destination(value: str) -> str:
    normalized = value.strip().lower()
    if normalized not in DESTINATIONS:
        raise DomainError("invalid_destination", "Destination is not supported", 422)
    return normalized


def _payload(asset_id: UUID, part: str, destination: str) -> dict[str, str]:
    return {"asset_id": str(asset_id), "destination": destination, "part": part}


def propose(
    session: Session,
    actor: Actor,
    asset_id: UUID,
    part: str,
    destination: str,
    idempotency_key: str,
    now: datetime | Callable[[], datetime],
    *,
    confirmation_ttl_seconds: int = 600,
) -> Action:
    if not idempotency_key.strip():
        raise DomainError("invalid_idempotency_key", "Idempotency key is required", 422)
    part = _part(part)
    destination = _destination(destination)
    payload = _payload(asset_id, part, destination)
    request_hash = actions._canonical_hash(payload)
    actions._lock_tenant(session, actor.tenant_id)
    current_now = _now(now)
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
    asset = actions._owned_asset(session, actor, asset_id)
    eligibility = policies.replacement_eligibility(session, actor, asset_id, part, current_now)
    if not eligibility["eligible"]:
        raise DomainError(str(eligibility["reason"]), "Replacement is not eligible", 409)
    action = Action(
        id=uuid4(),
        tenant_id=actor.tenant_id,
        customer_id=actor.customer_id,
        kind="PART_REPLACEMENT",
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        payload=payload,
        payload_hash="",
        policy_version=policies.POLICY_VERSION,
        asset_version=asset.version,
        booking_version=None,
        slot_version=None,
        created_at=current_now,
    )
    action.payload_hash = actions._canonical_hash(actions._confirmation_material(action))
    confirmation = Confirmation(
        tenant_id=actor.tenant_id,
        customer_id=actor.customer_id,
        action_id=action.id,
        payload_hash=action.payload_hash,
        expires_at=current_now + timedelta(seconds=confirmation_ttl_seconds),
    )
    session.add_all([action, confirmation])
    session.flush()
    return action


def confirm(
    session: Session,
    actor: Actor,
    action_id: UUID,
    confirmation_id: UUID,
    payload_hash: str,
    now: datetime | Callable[[], datetime],
) -> Action:
    """Reserve stock and enqueue exactly one external request in this transaction."""
    actions._lock_tenant(session, actor.tenant_id)
    current_now = _now(now)
    action = actions.get_action(session, actor, action_id)
    locked_action = session.scalar(select(Action).where(Action.id == action.id).with_for_update())
    assert locked_action is not None
    action = locked_action
    confirmation = actions._confirmation(session, action, lock=True)
    actions._require_confirmation_binding(action, confirmation, confirmation_id, payload_hash)
    if action.status != "NEEDS_CONFIRMATION":
        return action
    actions._require_current_conversation_action(session, action)
    if current_now >= confirmation.expires_at:
        raise DomainError("confirmation_expired", "Confirmation has expired", 410)
    if action.policy_version != policies.POLICY_VERSION:
        raise DomainError("confirmation_conflict", "Policy version changed", 409)

    asset_id = UUID(str(action.payload["asset_id"]))
    asset = actions._owned_asset(session, actor, asset_id)
    if asset.version != action.asset_version:
        raise DomainError("confirmation_conflict", "Asset version changed", 409)
    part = _part(str(action.payload["part"]))
    destination = _destination(str(action.payload["destination"]))
    eligibility = policies.replacement_eligibility(session, actor, asset_id, part, current_now)
    if not eligibility["eligible"]:
        raise DomainError(str(eligibility["reason"]), "Replacement is not eligible", 409)
    inventory = session.scalar(
        select(Inventory)
        .where(Inventory.tenant_id == actor.tenant_id, Inventory.part == part)
        .with_for_update()
    )
    if inventory is None or inventory.available < 1:
        raise DomainError("stock_unavailable", "Part is out of stock", 409)

    inventory.available -= 1
    inventory.reserved += 1
    replacement = ReplacementRecord(
        tenant_id=actor.tenant_id,
        customer_id=actor.customer_id,
        action_id=action.id,
        asset_id=asset.id,
        part=part,
        destination=destination,
        status="QUEUED",
        confirmed_at=current_now,
    )
    session.add(replacement)
    session.flush()
    session.add(
        OutboxJob(
            id=uuid4(),
            tenant_id=actor.tenant_id,
            customer_id=actor.customer_id,
            action_id=action.id,
            replacement_id=replacement.id,
            status="READY",
            attempts=0,
            next_attempt_at=current_now,
        )
    )
    action.status = "QUEUED"
    action.result = {
        "destination": destination,
        "external_id": None,
        "part": part,
        "replacement_id": str(replacement.id),
        "status": "QUEUED",
    }
    confirmation.consumed_at = current_now
    session.flush()
    return action


def replacement_view(
    replacement: ReplacementRecord, job: OutboxJob | None = None
) -> dict[str, Any]:
    return {
        "id": str(replacement.id),
        "action_id": str(replacement.action_id) if replacement.action_id else None,
        "asset_id": str(replacement.asset_id),
        "part": replacement.part,
        "destination": replacement.destination,
        "status": replacement.status,
        "confirmed_at": replacement.confirmed_at,
        "external_id": replacement.external_id,
        "attempts": job.attempts if job else None,
        "last_error": job.last_error if job else None,
    }
