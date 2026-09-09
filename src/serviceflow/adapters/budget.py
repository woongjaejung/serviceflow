"""Durable pre-call reservations; restart and concurrent requests cannot reset caps."""

from typing import Any
from uuid import UUID

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from serviceflow.adapters.llm import AdapterError
from serviceflow.db.models import LlmBudget, LlmCall
from serviceflow.settings import Settings

BUDGET_ID = "s2-default"
RESTORE_LOCK_ID = "s6-restored-budget-review-required"


def cost_micro_usd(input_tokens: int, output_tokens: int) -> int:
    # Luna standard price: $0.20/$1.20 per million input/output tokens.
    # No cache discounts assumed. Ceiling prevents rounding down the reservation.
    return (input_tokens + 6 * output_tokens + 4) // 5


def reserve_call(engine: Engine, settings: Settings, call_id: UUID, input_bound: int) -> None:
    reserve = cost_micro_usd(input_bound, settings.llm_max_output_tokens)
    with Session(engine) as session, session.begin():
        session.execute(
            insert(LlmBudget)
            .values(id=BUDGET_ID, calls=0, reserved_micro_usd=0)
            .on_conflict_do_nothing()
        )
        budget = session.scalar(
            select(LlmBudget).where(LlmBudget.id == BUDGET_ID).with_for_update()
        )
        assert budget is not None
        if session.get(LlmBudget, RESTORE_LOCK_ID) is not None:
            raise AdapterError("MODEL_RESTORE_REVIEW_REQUIRED")
        if session.get(LlmCall, call_id) is not None:
            raise AdapterError("MODEL_CALL_ALREADY_ATTEMPTED")
        if settings.llm_max_calls is not None and budget.calls >= settings.llm_max_calls:
            raise AdapterError("MODEL_CALL_LIMIT")
        if budget.reserved_micro_usd + reserve > settings.llm_budget_micro_usd:
            raise AdapterError("MODEL_BUDGET_LIMIT")
        budget.calls += 1
        budget.reserved_micro_usd += reserve
        session.add(
            LlmCall(
                id=call_id,
                model=settings.llm_model,
                reasoning=settings.llm_reasoning_effort,
                status="STARTED",
                reserved_micro_usd=reserve,
            )
        )


def _count(usage: dict[str, Any], name: str) -> int | None:
    value = usage.get(name)
    return value if type(value) is int and value >= 0 else None


def finish_call(
    engine: Engine,
    call_id: UUID,
    usage: dict[str, Any] | None,
    duration_ms: int,
    error_code: str | None,
) -> None:
    with Session(engine) as session, session.begin():
        budget = session.scalar(
            select(LlmBudget).where(LlmBudget.id == BUDGET_ID).with_for_update()
        )
        call = session.get(LlmCall, call_id)
        assert budget is not None and call is not None
        if call.status != "STARTED":
            return
        call.duration_ms, call.error_code = duration_ms, error_code
        incoming = _count(usage, "input_tokens") if usage else None
        outgoing = _count(usage, "output_tokens") if usage else None
        if incoming is not None and outgoing is not None:
            call.input_tokens, call.output_tokens = incoming, outgoing
            details = usage.get("output_tokens_details", {}) if usage else {}
            call.reasoning_tokens = (
                _count(details, "reasoning_tokens") if isinstance(details, dict) else None
            )
            actual = cost_micro_usd(incoming, outgoing)
            call.actual_micro_usd = actual
            budget.reserved_micro_usd += actual - call.reserved_micro_usd
            call.status = "FAILED" if error_code else "SUCCEEDED"
        else:
            # Request may have reached the provider; never refund an unknown outcome.
            call.status = "UNKNOWN"


def budget_status(engine: Engine, settings: Settings) -> dict[str, Any]:
    with Session(engine) as session:
        budget = session.get(LlmBudget, BUDGET_ID)
        used = budget.reserved_micro_usd if budget else 0
        return {
            "restore_review_required": session.get(LlmBudget, RESTORE_LOCK_ID) is not None,
            "mode": settings.llm_mode,
            "model": settings.llm_model,
            "reasoning": settings.llm_reasoning_effort,
            "calls": budget.calls if budget else 0,
            "max_calls": settings.llm_max_calls,
            "charged_or_reserved_usd": used / 1_000_000,
            "budget_usd": settings.llm_budget_micro_usd / 1_000_000,
            "remaining_usd": max(0, settings.llm_budget_micro_usd - used) / 1_000_000,
        }


def lock_restored_budget(engine: Engine) -> None:
    """Freeze paid requests after restore without falsifying the preserved usage counters.

    A distinct budget identity is a durable lock marker, never counted as paid usage.
    Old snapshots may predate paid requests. Unlock requires external reconciliation.
    """
    with Session(engine) as session, session.begin():
        session.execute(
            insert(LlmBudget)
            .values(id=RESTORE_LOCK_ID, calls=0, reserved_micro_usd=0)
            .on_conflict_do_nothing()
        )
