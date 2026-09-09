"""Lease-based shipping outbox worker; never holds a database lock during HTTP."""

import argparse
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from serviceflow.adapters.shipping import ShippingAdapter, ShippingRequest, ShippingResult
from serviceflow.db.models import Action, Inventory, OutboxJob, ReplacementRecord, Tenant
from serviceflow.telemetry import configure, span

LEASE_SECONDS = 30
MAX_ATTEMPTS = 6
RETRY_DELAYS = (2, 4, 8, 16, 32)


@dataclass(frozen=True)
class Claim:
    job_id: UUID
    token: UUID
    request: ShippingRequest
    attempt: int
    traceparent: str | None = None


def _current(now: Callable[[], datetime]) -> datetime:
    value = now()
    if value.tzinfo is None:
        raise ValueError("worker clock must return an aware UTC datetime")
    return value


def _lock_tenant(session: Session, tenant_id: UUID) -> None:
    tenant = session.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise RuntimeError("outbox references a missing tenant")


def _candidate(session: Session, current: datetime) -> OutboxJob | None:
    return session.scalar(
        select(OutboxJob)
        .where(
            (OutboxJob.status == "READY") & (OutboxJob.next_attempt_at <= current)
            | ((OutboxJob.status == "RUNNING") & (OutboxJob.lease_until <= current))
        )
        .order_by(OutboxJob.next_attempt_at, OutboxJob.id)
        .limit(1)
    )


def claim(engine: Engine, now: Callable[[], datetime]) -> Claim | None:
    """Claim one ready/expired job after locking its tenant, action, and job."""
    with Session(engine) as session, session.begin():
        # This is intentionally an unlocked read.  Tenant lock below serializes all
        # mutations for that tenant before action/job/inventory rows are locked.
        current = _current(now)
        candidate = _candidate(session, current)
        if candidate is None:
            return None
        _lock_tenant(session, candidate.tenant_id)
        current = _current(now)
        job = session.scalar(
            select(OutboxJob)
            .where(
                OutboxJob.id == candidate.id,
                (OutboxJob.status == "READY") & (OutboxJob.next_attempt_at <= current)
                | ((OutboxJob.status == "RUNNING") & (OutboxJob.lease_until <= current)),
            )
            .execution_options(populate_existing=True)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        action = session.scalar(
            select(Action)
            .where(
                Action.id == job.action_id,
                Action.tenant_id == job.tenant_id,
                Action.customer_id == job.customer_id,
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        replacement = session.scalar(
            select(ReplacementRecord)
            .where(
                ReplacementRecord.id == job.replacement_id,
                ReplacementRecord.tenant_id == job.tenant_id,
                ReplacementRecord.customer_id == job.customer_id,
                ReplacementRecord.action_id == job.action_id,
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if (
            action is None
            or replacement is None
            or action.status in {"SUCCEEDED", "FAILED", "NEEDS_HUMAN"}
        ):
            return None
        if job.attempts >= MAX_ATTEMPTS:
            job.status = "NEEDS_HUMAN"
            job.lease_token = None
            job.lease_until = None
            replacement.status = "NEEDS_HUMAN"
            action.status = "NEEDS_HUMAN"
            action.result = _result(replacement)
            return None
        token = uuid4()
        job.status = "RUNNING"
        job.attempts += 1
        job.lease_token = token
        job.lease_until = current + timedelta(seconds=LEASE_SECONDS)
        action.status = "EXECUTING"
        replacement.status = "EXECUTING"
        action.result = _result(replacement)
        request = _request(job, replacement)
        return Claim(job.id, token, request, job.attempts, action.traceparent)


def _request(job: OutboxJob, replacement: ReplacementRecord) -> ShippingRequest:
    return ShippingRequest(
        key=f"{job.tenant_id}:{job.action_id}",
        tenant_id=str(job.tenant_id),
        asset_id=str(replacement.asset_id),
        part=replacement.part,
        destination=replacement.destination or "",
    )


def _result(replacement: ReplacementRecord) -> dict[str, str | None]:
    return {
        "destination": replacement.destination,
        "external_id": replacement.external_id,
        "part": replacement.part,
        "replacement_id": str(replacement.id),
        "status": replacement.status,
    }


def _error(result: ShippingResult) -> str:
    return (result.reason or result.status.lower())[:500]


def finish(
    engine: Engine, claim: Claim, result: ShippingResult, now: Callable[[], datetime]
) -> bool:
    """Finalize a valid lease once; unknown effects retain the stock reservation."""
    with Session(engine) as session, session.begin():
        # The claim is the safe tenant identity; do not lock the job before it.
        _lock_tenant(session, UUID(claim.request.tenant_id))
        current = _current(now)
        job = session.scalar(
            select(OutboxJob)
            .where(
                OutboxJob.id == claim.job_id,
                OutboxJob.tenant_id == UUID(claim.request.tenant_id),
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if job is None:
            return False
        action = session.scalar(
            select(Action)
            .where(
                Action.id == job.action_id,
                Action.tenant_id == job.tenant_id,
                Action.customer_id == job.customer_id,
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if (
            action is None
            or job.lease_token != claim.token
            or job.lease_until is None
            or job.lease_until <= current
            or job.status != "RUNNING"
            or action.status in {"SUCCEEDED", "FAILED", "NEEDS_HUMAN"}
        ):
            return False
        replacement = session.scalar(
            select(ReplacementRecord)
            .where(
                ReplacementRecord.id == job.replacement_id,
                ReplacementRecord.tenant_id == job.tenant_id,
                ReplacementRecord.customer_id == job.customer_id,
                ReplacementRecord.action_id == job.action_id,
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if (
            replacement is None
            or action.id != job.action_id
            or claim.request != _request(job, replacement)
        ):
            return False
        inventory = session.scalar(
            select(Inventory)
            .where(Inventory.tenant_id == job.tenant_id, Inventory.part == replacement.part)
            .with_for_update()
        )
        if inventory is None or inventory.reserved < 1:
            raise RuntimeError("pending replacement has no owned stock reservation")
        job.lease_token = None
        job.lease_until = None
        if result.status == "ACCEPTED" and result.external_id:
            inventory.reserved -= 1
            job.status = "DONE"
            replacement.status = "SUCCEEDED"
            replacement.external_id = result.external_id
            action.status = "SUCCEEDED"
        elif result.status == "REJECTED":
            inventory.reserved -= 1
            inventory.available += 1
            job.status = "DONE"
            replacement.status = "FAILED"
            action.status = "FAILED"
        else:
            job.last_error = _error(result)
            if job.attempts >= MAX_ATTEMPTS:
                job.status = "NEEDS_HUMAN"
                replacement.status = "NEEDS_HUMAN"
                action.status = "NEEDS_HUMAN"
            else:
                job.status = "READY"
                job.next_attempt_at = current + timedelta(seconds=RETRY_DELAYS[job.attempts - 1])
                replacement.status = "UNKNOWN_EXTERNAL_RESULT"
                action.status = "UNKNOWN_EXTERNAL_RESULT"
        action.result = _result(replacement)
        return True


def run_once(
    engine: Engine,
    adapter: ShippingAdapter,
    now: Callable[[], datetime],
    *,
    pause_file: Path | None = None,
) -> bool:
    if pause_file is not None and pause_file.exists():
        return False
    try:
        claimed = claim(engine, now)
    except SQLAlchemyError:
        return False
    if claimed is None:
        return False
    with span(
        "worker.dispatch",
        parent=claimed.traceparent,
        job_id=str(claimed.job_id),
        attempt=claimed.attempt,
    ):
        try:
            result = adapter.lookup(claimed.request)
            if result.status == "NOT_FOUND":
                result = adapter.submit(claimed.request)
        except Exception:
            result = ShippingResult("UNKNOWN", reason="adapter_exception")
        try:
            return finish(engine, claimed, result, now)
        except SQLAlchemyError:
            return False


def _utc_now() -> datetime:
    return datetime.now(UTC)


def main() -> None:
    from serviceflow.adapters.shipping import HttpShippingAdapter
    from serviceflow.db.session import build_engine
    from serviceflow.settings import Settings

    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    if settings.telemetry_enabled:
        configure(settings.telemetry_directory)
    engine = build_engine(settings)
    adapter = HttpShippingAdapter(settings.shipping_base_url)
    try:
        while True:
            ran = run_once(engine, adapter, _utc_now, pause_file=Path(settings.write_pause_file))
            if args.once:
                return
            if not ran:
                time.sleep(1)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
