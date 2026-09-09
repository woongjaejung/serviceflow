from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.db.models import Asset, ReplacementRecord
from serviceflow.domain.contracts import Actor, DomainError

POLICY_VERSION = "demo-v1"
WARRANTY_PERIOD = timedelta(days=365)
DUPLICATE_PART_PERIOD = timedelta(days=30)
CANONICAL_PARTS = frozenset({"filter", "motor"})
BLOCKING_REPLACEMENT_STATUSES = {
    "QUEUED",
    "EXECUTING",
    "UNKNOWN_EXTERNAL_RESULT",
    "NEEDS_HUMAN",
}


def warranty_active(purchased_at: datetime, now: datetime) -> bool:
    return purchased_at <= now < purchased_at + WARRANTY_PERIOD


def duplicate_part_allowed(confirmed_at: datetime, now: datetime) -> bool:
    return now >= confirmed_at + DUPLICATE_PART_PERIOD


def replacement_eligibility(
    session: Session, actor: Actor, asset_id: UUID, part: str, now: datetime
) -> dict[str, bool | str]:
    asset = session.scalar(
        select(Asset).where(
            Asset.id == asset_id,
            Asset.tenant_id == actor.tenant_id,
            Asset.customer_id == actor.customer_id,
        )
    )
    if asset is None:
        raise DomainError("not_found", "Asset not found", 404)
    normalized_part = part.strip().lower()
    if not normalized_part:
        return {"eligible": False, "reason": "part_required", "policy_version": POLICY_VERSION}
    if not warranty_active(asset.purchased_at, now):
        return {"eligible": False, "reason": "warranty_expired", "policy_version": POLICY_VERSION}
    records = session.scalars(
        select(ReplacementRecord).where(
            ReplacementRecord.tenant_id == actor.tenant_id,
            ReplacementRecord.asset_id == asset_id,
            ReplacementRecord.part == normalized_part,
        )
    )
    for record in records:
        if record.status in BLOCKING_REPLACEMENT_STATUSES:
            return {
                "eligible": False,
                "reason": "replacement_in_progress",
                "policy_version": POLICY_VERSION,
            }
        if (
            record.status == "SUCCEEDED"
            and record.confirmed_at is not None
            and not duplicate_part_allowed(record.confirmed_at, now)
        ):
            return {
                "eligible": False,
                "reason": "duplicate_recent_part",
                "policy_version": POLICY_VERSION,
            }
    return {"eligible": True, "reason": "eligible", "policy_version": POLICY_VERSION}
