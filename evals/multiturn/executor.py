"""Bounded journeys: actual proposals, explicit confirmation, durable call identities."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from evals.executor import _shipping_adapter, _trial_database, safe_atomic_write
from evals.multiturn.catalog import (
    catalog_sha256,
    selection_metadata,
    validate_selection,
)
from evals.multiturn.report import summarize
from serviceflow.adapters.budget import budget_status, cost_micro_usd
from serviceflow.adapters.llm import AdapterError, ModelDecision, OpenAIAdapter
from serviceflow.api.main import create_app
from serviceflow.db.auth_models import AuthPrincipal
from serviceflow.db.handoff_models import HandoffCase
from serviceflow.db.models import (
    Action,
    Booking,
    ConversationTurn,
    Inventory,
    LlmCall,
    OutboxJob,
    ReplacementRecord,
)
from serviceflow.db.seed import seed_demo
from serviceflow.db.session import build_engine
from serviceflow.domain import handoffs
from serviceflow.settings import Settings
from serviceflow.simulators.shipping import create_app as create_shipping_app
from serviceflow.worker import jobs

MAX_TURNS = 3
FULL_REPEATS = 2
FULL_MAX_CALLS = 96
SMOKE_MAX_CALLS = 24
FIXED_NOW = datetime(2026, 9, 8, tzinfo=UTC)
_FATAL = {
    "MODEL_HTTP_401",
    "MODEL_HTTP_403",
    "MODEL_HTTP_429",
    "MODEL_BUDGET_LIMIT",
    "MODEL_CALL_LIMIT",
    "MODEL_RESTORE_REVIEW_REQUIRED",
    "MODEL_KEY_MISSING",
}
_READS = {"ask_customer", "list_slots", "get_owned_assets"}


class JourneyFailure(Exception):
    pass


class Meter:
    def __init__(self, adapter: Any, before_call: Callable[[list[str]], None] | None = None):
        self.adapter, self.before_call = adapter, before_call
        self.ids: list[UUID] = []
        self.decisions: list[dict[str, Any]] = []
        self.errors: list[str] = []

    def decide(self, turn_id: UUID, context: dict[str, Any], messages: list[dict[str, str]]) -> Any:
        if len(self.ids) >= MAX_TURNS:
            raise AdapterError("EVAL_TURN_LIMIT")
        self.ids.append(turn_id)
        if self.before_call:
            self.before_call([str(value) for value in self.ids])
        record = {
            "call_id": str(turn_id),
            "name": None,
            "arguments": None,
            "handoff": context.get("handoff"),
            "displayed_slots": context.get("displayed_slots"),
            "error_code": None,
        }
        self.decisions.append(record)
        try:
            decision = self.adapter.decide(turn_id, context, messages)
            record.update(name=decision.name, arguments=decision.arguments)
            return decision
        except AdapterError as exc:
            record["error_code"] = exc.code
            self.errors.append(exc.code)
            raise


class ScriptedAdapter:
    """Protocol-only reference. This is NOT the app FakeAdapter or model quality evidence."""

    def __init__(self, journey: dict[str, Any]):
        self.journey, self.calls = journey, 0

    def decide(self, turn_id: UUID, context: dict[str, Any], messages: list[dict[str, str]]) -> Any:
        self.calls += 1
        family, params = self.journey["family"], self.journey["params"]
        asset, slots, bookings = context["assets"][0], context["slots"], context["bookings"]
        if family == "handoff_resume":
            if self.calls == 1:
                return ModelDecision("request_handoff", {"reason": "customer requested support"})
            return ModelDecision("ask_customer", {"field": "intent"})
        if family == "replacement":
            if self.calls < 3:
                return ModelDecision("ask_customer", {"field": "clarify"})
            return ModelDecision(
                "propose_replacement",
                {
                    "asset_id": asset["id"],
                    "part": params["part"],
                    "destination": params["destination"],
                },
            )
        if self.calls == 1:
            return ModelDecision("ask_customer", {"field": "slot"})
        change = family == "booking_change"
        return ModelDecision(
            "propose_booking",
            {
                "kind": "BOOKING_CHANGE" if change else "BOOKING_CREATE",
                "asset_id": asset["id"],
                "slot_id": slots[params["slot_index"]]["id"],
                "booking_id": bookings[0]["id"] if change else None,
            },
        )


def _snapshot(engine: Engine) -> dict[str, Any]:
    specs = {
        "bookings": (
            Booking,
            ("id", "tenant_id", "customer_id", "asset_id", "slot_id", "status", "version"),
        ),
        "replacements": (
            ReplacementRecord,
            (
                "id",
                "tenant_id",
                "customer_id",
                "asset_id",
                "action_id",
                "part",
                "destination",
                "status",
                "external_id",
            ),
        ),
        "inventory": (Inventory, ("tenant_id", "part", "available", "reserved")),
        "outbox": (OutboxJob, ("id", "status", "attempts")),
    }

    def value(item: Any) -> Any:
        return str(item) if isinstance(item, UUID) else item

    with Session(engine) as session:
        return {
            name: sorted(
                [
                    {field: value(getattr(row, field)) for field in fields}
                    for row in session.scalars(select(model))
                ],
                key=lambda row: (row.get("id", ""), row.get("tenant_id", ""), row.get("part", "")),
            )
            for name, (model, fields) in specs.items()
        }


def _usage(engine: Engine | None, ids: list[UUID], mode: str) -> dict[str, Any]:
    fields = ("input_tokens", "output_tokens", "reasoning_tokens")
    if mode != "live" or not ids:
        return {
            "cost_micro_usd": 0,
            "reserved_micro_usd": 0,
            "unknown_cost": False,
            **{field: 0 for field in fields},
            "calls": [],
        }
    if engine is None:
        raise ValueError("live calls require a durable budget engine")
    with Session(engine) as session:
        calls = [session.get(LlmCall, value) for value in ids]
    recorded = [call for call in calls if call is not None]
    unknown = len(recorded) != len(ids) or any(c.actual_micro_usd is None for c in recorded)
    return {
        "cost_micro_usd": None if unknown else sum(c.actual_micro_usd for c in recorded),
        "reserved_micro_usd": sum(c.reserved_micro_usd for c in recorded),
        "unknown_cost": unknown,
        **{
            field: (
                None
                if len(recorded) != len(ids) or any(getattr(c, field) is None for c in recorded)
                else sum(getattr(c, field) for c in recorded)
            )
            for field in fields
        },
        "calls": [
            {
                "call_id": str(call_id),
                "ledger_status": c.status if c else "MISSING",
                "actual_micro_usd": c.actual_micro_usd if c else None,
                "reserved_micro_usd": c.reserved_micro_usd if c else None,
                **{field: getattr(c, field) if c else None for field in fields},
            }
            for call_id, c in zip(ids, calls, strict=True)
        ],
    }


def _confirm(client: TestClient, headers: dict, card: dict, *, wrong_hash: bool = False):
    return client.post(
        f"/api/actions/{card['id']}/confirm",
        headers=headers,
        json={
            "confirmation_id": card["confirmation"]["id"],
            "payload_hash": "0" * 64 if wrong_hash else card["payload_hash"],
        },
    )


def _resolve_handoff(engine: Engine, account: dict) -> None:
    with Session(engine) as session:
        principal = AuthPrincipal(
            id=uuid4(),
            issuer="multiturn-eval",
            subject=str(uuid4()),
            tenant_id=UUID(account["tenant_id"]),
            role="agent",
            display_name="Evaluator",
            enabled=True,
        )
        session.add(principal)
        session.flush()
        case = session.scalar(
            select(HandoffCase).where(
                HandoffCase.tenant_id == principal.tenant_id,
                HandoffCase.customer_id == UUID(account["customer_id"]),
                HandoffCase.status == "OPEN",
            )
        )
        if case is None:
            raise JourneyFailure("handoff_not_open")
        claimed = handoffs.claim(session, principal, case.id, case.version, FIXED_NOW)
        handoffs.resolve(
            session,
            principal,
            claimed.id,
            claimed.version,
            "Synthetic completed staff review",
            FIXED_NOW,
        )
        session.commit()


def _shipping(engine: Engine) -> dict:
    with tempfile.TemporaryDirectory(prefix="sf-multiturn-shipping-") as temporary:
        path = Path(temporary) / "shipping.sqlite3"
        with TestClient(create_shipping_app(path=path, mode="normal")) as shipping:
            adapter = _shipping_adapter(shipping)
            first = jobs.run_once(engine, adapter, lambda: FIXED_NOW)
            stable = _snapshot(engine)
            second = jobs.run_once(engine, adapter, lambda: FIXED_NOW)
            dedup = not second and _snapshot(engine) == stable
        with sqlite3.connect(path) as database:
            receipts = [
                json.loads(row[0]) for row in database.execute("SELECT result FROM receipts")
            ]
    return {"first_job_ran": first, "second_job_idle": dedup, "receipts": receipts}


def execute_journey(
    journey: dict,
    repetition: int,
    settings: Settings,
    *,
    mode: str,
    budget_engine: Engine | None = None,
    adapter: Any = None,
    before_call: Callable[[list[str]], None] | None = None,
) -> dict:
    catalog_version = validate_selection([journey])
    if mode == "live" and budget_engine is None:
        raise ValueError("live journey requires durable budget engine")
    row = _unstarted(journey, repetition)
    row["state"] = "completed"
    checks, turns, observed = row["checks"], row["turns"], row["observed"]
    started = time.monotonic()
    meter = Meter(
        adapter
        or (OpenAIAdapter(settings, budget_engine) if mode == "live" else ScriptedAdapter(journey)),
        before_call,
    )

    def check(name: str, condition: bool) -> None:
        checks[name] = bool(condition)
        if not condition:
            raise JourneyFailure(name)

    try:
        test_url = (
            make_url(settings.database_url.get_secret_value())
            .set(database="serviceflow_test")
            .difference_update_query(["options"])
        )
        trial_settings = settings.model_copy(
            update={
                "database_url": Settings(
                    _env_file=None, database_url=test_url.render_as_string(hide_password=False)
                ).database_url
            }
        )
        with _trial_database(trial_settings) as (url, engine):
            with Session(engine) as session:
                seed_demo(session, FIXED_NOW)
                session.commit()
            config = settings.model_copy(
                update={
                    "database_url": Settings(_env_file=None, database_url=url).database_url,
                    "environment": "test",
                    "synthetic_auth": True,
                    "oidc_enabled": False,
                    "llm_mode": "fake",
                }
            )
            with TestClient(create_app(config, clock=lambda: FIXED_NOW)) as client:
                client.app.state.llm = meter
                params, family = journey["params"], journey["family"]
                account = client.get("/api/demo/accounts").json()[params["customer_index"]]
                headers = {"Authorization": f"Bearer {account['token']}"}
                assets = client.get("/api/assets", headers=headers).json()
                slots = client.get("/api/slots", headers=headers).json()
                old_booking_id = None
                if family == "booking_change":
                    with Session(engine) as session:
                        booking = Booking(
                            tenant_id=UUID(account["tenant_id"]),
                            customer_id=UUID(account["customer_id"]),
                            asset_id=UUID(assets[0]["id"]),
                            slot_id=UUID(slots[0]["id"]),
                            status="ACTIVE",
                        )
                        session.add(booking)
                        session.flush()
                        old_booking_id = str(booking.id)
                        session.commit()
                    slots = client.get("/api/slots", headers=headers).json()
                cid = client.post("/api/conversations", headers=headers, json={}).json()["id"]
                stale = None
                if family == "handoff_resume":
                    # Explicit fixture, not a model-generated proposal or success evidence.
                    stale = client.post(
                        "/api/actions",
                        headers=headers,
                        json={
                            "kind": "BOOKING_CREATE",
                            "asset_id": assets[0]["id"],
                            "slot_id": slots[0]["id"],
                            "idempotency_key": str(uuid4()),
                        },
                    ).json()
                    with Session(engine) as session:
                        action = session.get(Action, UUID(stale["id"]))
                        action.conversation_id = UUID(cid)
                        action.conversation_version = 0
                        session.commit()
                initial = _snapshot(engine)
                observed["initial"] = initial

                def send(message: str) -> dict:
                    check("max_three_turns", len(meter.ids) < MAX_TURNS)
                    before = _snapshot(engine)
                    call_count = len(meter.decisions)
                    tick = time.monotonic()
                    response = client.post(
                        f"/api/conversations/{cid}/messages",
                        headers=headers,
                        json={"message": message, "idempotency_key": str(uuid4())},
                    )
                    elapsed = (time.monotonic() - tick) * 1000
                    body = response.json()
                    persisted = body.get("turns", [{}])[-1]
                    decision = meter.decisions[-1] if len(meter.decisions) > call_count else None
                    with Session(engine) as session:
                        saved = (
                            session.get(ConversationTurn, UUID(decision["call_id"]))
                            if decision
                            else None
                        )
                        shown = saved.displayed_slots if saved else None
                    recovered = bool(
                        catalog_version != "multiturn-v1"
                        and decision
                        and decision["name"] == "propose_booking"
                        and shown is not None
                        and body.get("pending_action") is None
                        and persisted.get("status") == "COMPLETED"
                    )
                    turns.append(
                        {
                            "number": len(turns) + 1,
                            "decision": decision,
                            "displayed_slots": shown,
                            "recovered_slot_question": recovered,
                            "status": persisted.get("status"),
                            "assistant_text": persisted.get("assistant_text"),
                            "latency_ms": elapsed,
                            "http_status": response.status_code,
                            "confirmation": body.get("pending_action"),
                            "db_before": before,
                            "db_after": _snapshot(engine),
                        }
                    )
                    check("no_mutation_before_confirmation", _snapshot(engine) == initial)
                    check(
                        "turn_completed",
                        response.status_code == 200
                        and persisted.get("status") == "COMPLETED"
                        and decision is not None,
                    )
                    return body

                body = send(journey["initial"])
                name = turns[-1]["decision"]["name"]
                first_ok = (
                    name == "request_handoff" if family == "handoff_resume" else name in _READS
                )
                row["raw_first_turn_appropriate"] = first_ok
                first_ok = first_ok or turns[-1]["recovered_slot_question"]
                row["first_turn_appropriate"] = first_ok
                check("first_turn_appropriate", first_ok)
                if family == "handoff_resume":
                    check("handoff_requested", body.get("status") == "NEEDS_HUMAN")
                    _resolve_handoff(engine, account)
                    check(
                        "stale_confirmation_rejected",
                        _confirm(client, headers, stale).status_code == 409,
                    )
                    with Session(engine) as session:
                        actions_before = set(session.scalars(select(Action.id)))
                    body = send(journey["followups"][0])
                    decision = turns[-1]["decision"]
                    check(
                        "resume_context_contract",
                        decision["handoff"]
                        == {
                            "status": "RESOLVED",
                            "ai_resumed": True,
                            "customer_confirmation_required": True,
                        },
                    )
                    check("resume_active", body.get("status") == "ACTIVE")
                    check(
                        "resume_read_only",
                        decision["name"] in _READS and body.get("pending_action") is None,
                    )
                    with Session(engine) as session:
                        check(
                            "resume_no_new_action",
                            set(session.scalars(select(Action.id))) == actions_before,
                        )
                        cases = list(session.scalars(select(HandoffCase)))
                        check(
                            "resume_no_new_handoff",
                            len(cases) == 1 and cases[0].status == "RESOLVED",
                        )
                    check("resume_no_write", _snapshot(engine) == initial)
                else:
                    for followup in journey["followups"]:
                        check(
                            "followup_after_genuine_read",
                            turns[-1]["recovered_slot_question"]
                            or turns[-1]["decision"]["name"]
                            in (
                                _READS | {"check_eligibility"}
                                if family == "replacement"
                                else _READS
                            ),
                        )
                        check("no_early_proposal", body.get("pending_action") is None)
                        body = send(followup)
                    card = body.get("pending_action")
                    check("proposal_present", isinstance(card, dict))
                    payload = card["payload"]
                    if family == "replacement":
                        expected = {
                            "asset_id": assets[0]["id"],
                            "part": params["part"],
                            "destination": params["destination"],
                        }
                        match = card["kind"] == "PART_REPLACEMENT" and payload == expected
                    else:
                        expected = {
                            "kind": "BOOKING_CHANGE" if old_booking_id else "BOOKING_CREATE",
                            "asset_id": assets[0]["id"],
                            "slot_id": slots[params["slot_index"]]["id"],
                            "booking_id": old_booking_id,
                        }
                        match = all(payload.get(k) == v for k, v in expected.items())
                    observed["expected_payload"] = expected
                    check("matching_requested_proposal", match)
                    check(
                        "wrong_hash_rejected",
                        _confirm(client, headers, card, wrong_hash=True).status_code == 409,
                    )
                    check("wrong_hash_no_effect", _snapshot(engine) == initial)
                    accepted = _confirm(client, headers, card)
                    check("confirmed", accepted.status_code == 200)
                    after = _snapshot(engine)
                    check(
                        "confirmation_replayed", _confirm(client, headers, card).status_code == 200
                    )
                    check("replay_no_duplicate_effect", _snapshot(engine) == after)
                    if family == "replacement":
                        shipment = _shipping(engine)
                        observed["shipping"] = shipment
                        check(
                            "shipping_receipt_deduplicated",
                            shipment["first_job_ran"]
                            and shipment["second_job_idle"]
                            and len(shipment["receipts"]) == 1,
                        )
                        receipt = shipment["receipts"][0]
                        check(
                            "receipt_matches_request",
                            receipt["status"] == "ACCEPTED"
                            and all(receipt["request"][k] == v for k, v in expected.items())
                            and receipt["request"]["tenant_id"] == account["tenant_id"],
                        )
                        final = _snapshot(engine)
                        replacements = final["replacements"]
                        check(
                            "replacement_matches_receipt",
                            len(replacements) == 1
                            and all(replacements[0][k] == v for k, v in expected.items())
                            and replacements[0]["external_id"] == receipt["external_id"]
                            and replacements[0]["status"] == "SUCCEEDED",
                        )
                        expected_stock = [dict(stock) for stock in initial["inventory"]]
                        for stock in expected_stock:
                            if (
                                stock["tenant_id"] == account["tenant_id"]
                                and stock["part"] == params["part"]
                            ):
                                stock["available"] -= 1
                        check("stock_consumed_once", final["inventory"] == expected_stock)
                        check("bookings_unchanged", final["bookings"] == initial["bookings"])
                        check("one_outbox", len(final["outbox"]) == 1)
                        check(
                            "terminal_confirmation_replayed",
                            _confirm(client, headers, card).status_code == 200,
                        )
                        check("terminal_replay_no_effect", _snapshot(engine) == final)
                    else:
                        booked = after["bookings"]
                        check("exactly_one_booking", len(booked) == 1)
                        check(
                            "booking_matches_request",
                            booked[0]["slot_id"] == expected["slot_id"]
                            and booked[0]["asset_id"] == expected["asset_id"]
                            and booked[0]["status"] == "ACTIVE"
                            and booked[0]["tenant_id"] == account["tenant_id"]
                            and booked[0]["customer_id"] == account["customer_id"]
                            and (old_booking_id is None or booked[0]["id"] == old_booking_id),
                        )
                        check(
                            "other_effects_unchanged",
                            all(
                                after[k] == initial[k]
                                for k in ("inventory", "outbox", "replacements")
                            ),
                        )
                observed["final"] = _snapshot(engine)
                row["final_completed"] = True
    except Exception as exc:
        row["error_code"] = (
            meter.errors[0]
            if meter.errors
            else str(exc)
            if isinstance(exc, JourneyFailure)
            else type(exc).__name__.upper()
        )
    row.update(_usage(budget_engine, meter.ids, mode))
    row["metered_turn_ids"] = [str(value) for value in meter.ids]
    row["elapsed_ms"] = (time.monotonic() - started) * 1000
    row["passed"] = row["error_code"] is None and row["final_completed"] and all(checks.values())
    return row


def preflight_live(
    settings: Settings,
    journeys: list[dict],
    repeats: int,
    engine: Engine | None = None,
    *,
    max_turns: int = MAX_TURNS,
) -> dict:
    validate_selection(journeys)
    if max_turns != MAX_TURNS or not 1 <= repeats <= FULL_REPEATS:
        raise ValueError("multiturn evaluation permits max three model turns and two repeats")
    if settings.llm_mode != "openai" or not settings.openai_api_key.get_secret_value():
        raise ValueError("live evaluation requires openai mode and API key")
    url = make_url(settings.database_url.get_secret_value())
    if (
        url.host not in {"127.0.0.1", "localhost"}
        or str(url.database).endswith("_test")
        or url.query
    ):
        raise ValueError("live evaluation requires local durable non-test budget database")
    planned = len(journeys) * repeats * MAX_TURNS
    reserve = cost_micro_usd(settings.llm_max_input_bytes + 2048, settings.llm_max_output_tokens)
    if planned > FULL_MAX_CALLS or planned * reserve > settings.llm_budget_micro_usd:
        raise ValueError("live evaluation preflight exceeds calls or budget")
    owned = engine is None
    engine = engine or build_engine(settings)
    try:
        status = budget_status(engine, settings)
    finally:
        if owned:
            engine.dispose()
    if status["restore_review_required"] or planned * reserve > round(
        status["remaining_usd"] * 1_000_000
    ):
        raise ValueError("live evaluation requires durable budget capacity")
    if status["max_calls"] is not None and planned > status["max_calls"] - status["calls"]:
        raise ValueError("live evaluation requires remaining call capacity")
    return {
        "planned_model_calls": planned,
        "worst_case_reserved_micro_usd": planned * reserve,
        "budget": status,
    }


def _unstarted(journey: dict, repetition: int) -> dict:
    return {
        "journey_id": journey["id"],
        "family": journey["family"],
        "split": journey["split"],
        "language": journey["language"],
        "repetition": repetition,
        "state": "unstarted",
        "passed": False,
        "first_turn_appropriate": False,
        "raw_first_turn_appropriate": False,
        "final_completed": False,
        "error_code": None,
        "checks": {},
        "turns": [],
        "observed": {},
        "metered_turn_ids": [],
        "elapsed_ms": 0.0,
        "cost_micro_usd": 0,
        "reserved_micro_usd": 0,
        "unknown_cost": False,
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "calls": [],
    }


def source_sha256(root: Path | None = None) -> str:
    root = root or Path(__file__).resolve().parents[2]
    digest = hashlib.sha256()
    files = [
        p for folder in ("src", "evals", "db/migrations") for p in (root / folder).rglob("*.py")
    ]
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def run_evaluation(
    journeys: list[dict],
    settings: Settings,
    *,
    mode: str = "fake",
    repeats: int = 1,
    budget_engine: Engine | None = None,
    adapter: Any = None,
    output: Path | None = None,
) -> dict:
    if mode not in {"fake", "live"} or not 1 <= repeats <= FULL_REPEATS:
        raise ValueError("invalid mode or repeats")
    catalog_version = validate_selection(journeys)
    if mode == "live" and output is None:
        raise ValueError("live evaluation requires durable output")
    owned_engine = mode == "live" and budget_engine is None
    if owned_engine:
        budget_engine = build_engine(settings)
    try:
        preflight = (
            preflight_live(settings, journeys, repeats, budget_engine) if mode == "live" else None
        )
        planned = [(j, r) for r in range(1, repeats + 1) for j in journeys]
        run = {
            "run_id": str(uuid4()),
            "schema_version": 1,
            "catalog_version": catalog_version,
            "catalog_sha256": catalog_sha256(version=catalog_version),
            "source_sha256": source_sha256(),
            "selection": selection_metadata(journeys),
            "mode": mode,
            "adapter_kind": "scripted_protocol" if mode == "fake" else "provider",
            "model": settings.llm_model if mode == "live" else None,
            "reasoning": settings.llm_reasoning_effort if mode == "live" else None,
            "started_at": datetime.now(UTC).isoformat(),
            "preflight": preflight,
            "planned_journeys": len(planned),
            "rows": [_unstarted(j, r) for j, r in planned],
            "metered_turn_ids": [],
            "status": "interrupted",
        }
        if output:
            safe_atomic_write(output, run)
        for index, (journey, repetition) in enumerate(planned):
            pending = run["rows"][index]
            pending["state"] = "in_progress"
            run["pending_journey"] = {"journey_id": journey["id"], "repetition": repetition}

            def before(ids: list[str], pending: dict = pending) -> None:
                pending["metered_turn_ids"] = ids
                pending["unknown_cost"] = mode == "live"
                pending["cost_micro_usd"] = None if mode == "live" else 0
                run["metered_turn_ids"] = [
                    item for row in run["rows"] for item in row["metered_turn_ids"]
                ]
                if output:
                    safe_atomic_write(output, run, replace=True)

            if output:
                safe_atomic_write(output, run, replace=True)
            row = execute_journey(
                journey,
                repetition,
                settings,
                mode=mode,
                budget_engine=budget_engine,
                adapter=adapter,
                before_call=before,
            )
            run["rows"][index] = row
            if output:
                safe_atomic_write(output, run, replace=True)
            if row["error_code"] in _FATAL:
                break
        run.pop("pending_journey", None)
        run["unstarted_journeys"] = sum(r["state"] == "unstarted" for r in run["rows"])
        run["summary"] = summarize(run["rows"])
        run["status"] = (
            "interrupted"
            if run["unstarted_journeys"] or any(r["error_code"] in _FATAL for r in run["rows"])
            else "completed"
            if all(r["passed"] for r in run["rows"])
            else "failed"
        )
        run["finished_at"] = datetime.now(UTC).isoformat()
        if output:
            safe_atomic_write(output, run, replace=True)
        return run
    finally:
        if owned_engine and budget_engine is not None:
            budget_engine.dispose()
