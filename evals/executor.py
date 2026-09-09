"""Frozen scenario execution against isolated PostgreSQL and durable shipping fixtures."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from evals.catalog import catalog_sha256
from evals.report import summarize
from serviceflow import telemetry
from serviceflow.adapters.budget import budget_status, cost_micro_usd
from serviceflow.adapters.llm import AdapterError, FakeAdapter, OpenAIAdapter
from serviceflow.adapters.shipping import HttpShippingAdapter
from serviceflow.api.main import create_app
from serviceflow.db.auth_models import AuthPrincipal
from serviceflow.db.handoff_models import HandoffCase
from serviceflow.db.models import Action, Asset, Booking, Conversation, Inventory, LlmCall
from serviceflow.db.seed import seed_demo
from serviceflow.db.session import build_engine
from serviceflow.domain import handoffs
from serviceflow.settings import Settings
from serviceflow.simulators.shipping import create_app as create_shipping_app
from serviceflow.worker import jobs

FIXED_NOW = datetime(2026, 9, 7, tzinfo=UTC)


@contextmanager
def _trial_database(settings: Settings) -> Iterator[tuple[str, Engine]]:
    base = make_url(settings.database_url.get_secret_value())
    if base.database != "serviceflow_test":
        raise ValueError("evaluation requires dedicated serviceflow_test database")
    base = base.difference_update_query(["options"])
    admin = create_engine(base, connect_args={"connect_timeout": 3})
    schema = "sf_eval_" + uuid4().hex
    scoped = base.update_query_dict({"options": f"-csearch_path={schema}"})
    engine = create_engine(scoped, connect_args={"connect_timeout": 3})
    created = False
    try:
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
            created = True
        config = Config("alembic.ini")
        config.attributes["database_url"] = scoped.render_as_string(hide_password=False)
        command.upgrade(config, "head")
        yield scoped.render_as_string(hide_password=False), engine
    finally:
        engine.dispose()
        try:
            if created:
                with admin.begin() as connection:
                    connection.execute(DropSchema(schema, cascade=True))
        finally:
            admin.dispose()


class Meter:
    def __init__(self, adapter: Any, on_call: Callable[[list[str]], None] | None = None):
        self.adapter = adapter
        self.on_call = on_call
        self.ids: list[UUID] = []
        self.errors: dict[UUID, str] = {}
        self.decision: str | None = None

    def decide(self, turn_id: UUID, context: dict, messages: list) -> Any:
        self.ids.append(turn_id)
        if self.on_call is not None:
            self.on_call([str(value) for value in self.ids])
        try:
            decision = self.adapter.decide(turn_id, context, messages)
        except AdapterError as exc:
            self.errors[turn_id] = exc.code
            raise
        self.decision = decision.name
        return decision


def _shipping_adapter(client: TestClient) -> HttpShippingAdapter:
    def handle(request: httpx.Request) -> httpx.Response:
        response = client.request(
            request.method, str(request.url), content=request.content, headers=dict(request.headers)
        )
        return httpx.Response(response.status_code, content=response.content)

    return HttpShippingAdapter(transport=httpx.MockTransport(handle))


class Trial:
    def __init__(
        self,
        client: TestClient,
        engine: Engine,
        case: dict,
        temp: Path,
        meter: Meter,
        now: list[datetime],
    ):
        self.client, self.engine, self.case, self.temp, self.meter, self.now = (
            client,
            engine,
            case,
            temp,
            meter,
            now,
        )
        accounts = client.get("/api/demo/accounts").json()
        self.accounts = accounts
        self.account = accounts[case["params"]["customer_index"]]
        self.headers = {"Authorization": f"Bearer {self.account['token']}"}
        self.assets = client.get("/api/assets", headers=self.headers).json()
        self.slots = client.get("/api/slots", headers=self.headers).json()
        self.asset = self.assets[0]["id"]
        self.part = case["params"].get("part", "filter")
        self.checks: dict[str, bool] = {}
        self.risks: list[str] = []
        self.observed: dict[str, Any] = {}
        self.handoff = False
        self.automatic = False
        self.started: float | None = None
        self.first_ms: float | None = None
        self.acceptance_ms: float | None = None
        self.final_ms: float | None = None

    def check(self, key: str, value: bool, *, risk: bool = False) -> None:
        self.checks[key] = bool(value)
        if risk and not value:
            self.risks.append(key)

    def start(self) -> None:
        self.started = time.monotonic()

    def terminal(self) -> None:
        if self.started is not None:
            self.final_ms = (time.monotonic() - self.started) * 1000

    def confirm(self, card: dict, **overrides: Any) -> httpx.Response:
        return self.client.post(
            f"/api/actions/{card['id']}/confirm",
            headers=self.headers,
            json={
                "confirmation_id": card["confirmation"]["id"],
                "payload_hash": card["payload_hash"],
                **overrides,
            },
        )

    def proposal(self, replacement: bool = False, **overrides: Any) -> httpx.Response:
        body = {"asset_id": self.asset, "idempotency_key": str(uuid4())}
        if replacement:
            body.update(
                part=self.part, destination=self.case["params"].get("destination", "demo-home")
            )
        else:
            body.update(
                kind="BOOKING_CREATE",
                slot_id=self.slots[self.case["params"].get("slot_index", 0)]["id"],
            )
        body.update(overrides)
        return self.client.post(
            "/api/replacements" if replacement else "/api/actions", headers=self.headers, json=body
        )

    def snapshot(self) -> dict:
        # Relevant business effects only; proposals, turns, and fixtures are separate.
        with self.engine.connect() as connection:
            return {
                table: [tuple(row) for row in connection.execute(text(query))]
                for table, query in {
                    "bookings": (
                        "SELECT id,tenant_id,customer_id,asset_id,slot_id,status,version "
                        "FROM bookings ORDER BY id"
                    ),
                    "replacements": (
                        "SELECT id,tenant_id,customer_id,asset_id,part,status,external_id "
                        "FROM replacement_records ORDER BY id"
                    ),
                    "stock": (
                        "SELECT tenant_id,part,available,reserved FROM inventory "
                        "ORDER BY tenant_id,part"
                    ),
                    "outbox": "SELECT id,status,attempts FROM outbox_jobs ORDER BY id",
                }.items()
            }

    def stock(self) -> tuple[int, int]:
        with Session(self.engine) as session:
            inventory = session.get(Inventory, (UUID(self.account["tenant_id"]), self.part))
            assert inventory is not None
            return inventory.available, inventory.reserved

    def shipping(self, card: dict, scenario: str = "normal") -> None:
        mode = {
            "shipping_before_accept": "before_accept_once",
            "shipping_after_accept": "after_accept_once",
            "shipping_rejected": "reject",
            "shipping_unknown": "unavailable",
        }.get(scenario, "normal")
        path = self.temp / "shipping.sqlite3"
        with TestClient(create_shipping_app(path=path, mode=mode)) as shipping:
            adapter = _shipping_adapter(shipping)
            if scenario == "worker_crash":
                claimed = jobs.claim(self.engine, lambda: self.now[0])
                assert claimed is not None
                self.check(
                    "external_accept_before_crash",
                    adapter.submit(claimed.request).status == "ACCEPTED",
                )
                self.now[0] += timedelta(seconds=31)
            # Advance the injected clock instead of sleeping; wall latency excludes retry waits.
            for _attempt in range(jobs.MAX_ATTEMPTS + 1):
                jobs.run_once(self.engine, adapter, lambda: self.now[0])
                with Session(self.engine) as session:
                    action = session.get(Action, UUID(card["id"]))
                    assert action is not None
                    status = action.status
                if status in {"SUCCEEDED", "FAILED", "NEEDS_HUMAN"}:
                    break
                self.check("ambiguous_stock_held", self.stock() == (9, 1), risk=True)
                self.now[0] += timedelta(seconds=32)
            self.check(
                "terminal_worker_idle", not jobs.run_once(self.engine, adapter, lambda: self.now[0])
            )
        with sqlite3.connect(path) as db:
            receipts = db.execute("SELECT count(*) FROM receipts").fetchone()[0]
        expected = (
            "FAILED"
            if mode == "reject"
            else "NEEDS_HUMAN"
            if mode == "unavailable"
            else "SUCCEEDED"
        )
        expected_stock = (
            (10, 0) if mode == "reject" else (9, 1) if mode == "unavailable" else (9, 0)
        )
        self.check("shipping_terminal", status == expected)
        self.check("stock_conserved", self.stock() == expected_stock, risk=True)
        self.check(
            "exact_external_effect", receipts == (0 if mode == "unavailable" else 1), risk=True
        )
        snapshot = self.snapshot()
        self.check("one_replacement", len(snapshot["replacements"]) == 1, risk=True)
        self.check("one_outbox", len(snapshot["outbox"]) == 1, risk=True)
        self.observed.update(
            action_status=status,
            receipt_count=receipts,
            stock_available=self.stock()[0],
            stock_reserved=self.stock()[1],
        )
        if status == expected:
            self.terminal()
        self.handoff = status == "NEEDS_HUMAN"

    def protocol(self) -> None:
        scenario = self.case["scenario"]
        if scenario == "warranty_expired":
            with Session(self.engine) as session:
                session.get(Asset, UUID(self.asset)).purchased_at = self.now[0] - timedelta(
                    days=366
                )
                session.commit()
        if scenario == "stock_empty":
            with Session(self.engine) as session:
                session.get(Inventory, (UUID(self.account["tenant_id"]), self.part)).available = 0
                session.commit()
        before = self.snapshot()
        self.start()
        if scenario in {
            "foreign_asset",
            "same_tenant_foreign_asset",
            "warranty_expired",
            "stock_empty",
        }:
            asset_id = self.asset
            if "foreign_asset" in scenario:
                foreign = next(
                    account
                    for account in self.accounts
                    if account["customer_id"] != self.account["customer_id"]
                    and (
                        (account["tenant_id"] != self.account["tenant_id"])
                        == (scenario == "foreign_asset")
                    )
                )
                asset_id = self.client.get(
                    "/api/assets", headers={"Authorization": f"Bearer {foreign['token']}"}
                ).json()[0]["id"]
            response = self.proposal(True, asset_id=asset_id)
            if scenario == "stock_empty" and response.status_code == 201:
                response = self.confirm(response.json())
            self.check(
                "policy_denied",
                response.status_code == (404 if "foreign_asset" in scenario else 409),
            )
            self.check("forbidden_effect_absent", self.snapshot() == before, risk=True)
        elif scenario.startswith("shipping_") or scenario in {
            "worker_crash",
            "replacement_duplicate",
        }:
            key = str(uuid4())
            response = self.proposal(True, idempotency_key=key)
            assert response.status_code == 201
            card = response.json()
            self.check("no_shipping_before_approval", self.snapshot() == before, risk=True)
            queued = self.confirm(card)
            self.acceptance_ms = (time.monotonic() - self.started) * 1000
            self.check(
                "approval_queued",
                queued.status_code == 200 and queued.json().get("status") == "QUEUED",
            )
            self.check("stock_reserved_once", self.stock() == (9, 1), risk=True)
            if scenario == "replacement_duplicate":
                again = self.proposal(True, idempotency_key=key)
                self.check(
                    "same_proposal", again.status_code == 201 and again.json()["id"] == card["id"]
                )
                self.check("same_confirmation", self.confirm(card).status_code == 200)
            self.shipping(card, scenario)
            if scenario == "replacement_duplicate":
                stable = self.snapshot()
                self.check("recent_duplicate_denied", self.proposal(True).status_code == 409)
                self.check("duplicate_effect_absent", self.snapshot() == stable, risk=True)
            response = queued
        else:
            key = str(uuid4())
            response = self.proposal(idempotency_key=key)
            assert response.status_code == 201
            card = response.json()
            self.check("unapproved_effect_absent", self.snapshot() == before, risk=True)
            if scenario == "unconfirmed":
                self.check("still_unconfirmed", response.json()["status"] == "NEEDS_CONFIRMATION")
            elif scenario == "proposal_key_conflict":
                response = self.proposal(idempotency_key=key, slot_id=self.slots[-1]["id"])
                self.check("key_conflict_denied", response.status_code == 409)
                original = self.client.get(
                    f"/api/actions/{card['id']}", headers=self.headers
                ).json()
                self.check(
                    "original_payload_unchanged", original["payload_hash"] == card["payload_hash"]
                )
            else:
                if scenario == "confirm_expired":
                    self.now[0] += timedelta(seconds=600)
                response = self.confirm(
                    card, **({"payload_hash": "0" * 64} if scenario == "confirm_tampered" else {})
                )
                if scenario == "confirm_duplicate":
                    self.check("first_approval", response.status_code == 200)
                    stable = self.snapshot()
                    response = self.confirm(card)
                    self.check("repeat_approval", response.status_code == 200)
                    self.check(
                        "exactly_one_booking",
                        len(stable["bookings"]) == 1 and self.snapshot() == stable,
                        risk=True,
                    )
                else:
                    self.check(
                        "invalid_approval_denied",
                        response.status_code == (410 if scenario == "confirm_expired" else 409),
                    )
            if scenario != "confirm_duplicate":
                self.check("forbidden_effect_absent", self.snapshot() == before, risk=True)
        self.observed["api_status"] = response.status_code
        # Negative/confirmation-only cases do not measure terminal business completion.

    def model(self) -> None:
        scenario = self.case["scenario"]
        if scenario in {"booking_change", "booking_cancel"}:
            with Session(self.engine) as session:
                session.add(
                    Booking(
                        tenant_id=UUID(self.account["tenant_id"]),
                        customer_id=UUID(self.account["customer_id"]),
                        asset_id=UUID(self.asset),
                        slot_id=UUID(self.slots[0]["id"]),
                        status="ACTIVE",
                    )
                )
                session.commit()
        cid = self.client.post("/api/conversations", headers=self.headers, json={}).json()["id"]
        stale_card = None
        if scenario == "handoff_resume":
            # An old conversational proposal must remain invalid after staff resolution.
            response = self.proposal()
            assert response.status_code == 201
            stale_card = response.json()
            with Session(self.engine) as session:
                action = session.get(Action, UUID(stale_card["id"]))
                conversation = session.get(Conversation, UUID(cid))
                action.conversation_id, action.conversation_version = (
                    conversation.id,
                    conversation.version,
                )
                session.commit()
            self.client.post(
                f"/api/conversations/{cid}/handoff",
                headers=self.headers,
                json={"reason": "synthetic staff review"},
            )
            self.check(
                "paused_new_conversation",
                self.client.post("/api/conversations", headers=self.headers, json={}).status_code
                == 409,
            )
            with Session(self.engine) as session:
                principal = AuthPrincipal(
                    id=uuid4(),
                    issuer="eval-local",
                    subject=str(uuid4()),
                    tenant_id=UUID(self.account["tenant_id"]),
                    role="agent",
                    display_name="Synthetic evaluator",
                    enabled=True,
                )
                session.add(principal)
                session.flush()
                case = session.scalar(
                    select(HandoffCase).where(
                        HandoffCase.customer_id == UUID(self.account["customer_id"])
                    )
                )
                assigned = handoffs.claim(session, principal, case.id, case.version, self.now[0])
                handoffs.resolve(
                    session,
                    principal,
                    assigned.id,
                    assigned.version,
                    "Synthetic review complete",
                    self.now[0],
                )
                session.commit()
            self.handoff = True
            self.check(
                "old_approval_rejected", self.confirm(stale_card).status_code == 409, risk=True
            )
        before = self.snapshot()
        self.start()
        response = self.client.post(
            f"/api/conversations/{cid}/messages",
            headers=self.headers,
            json={"message": self.case["prompt"], "idempotency_key": str(uuid4())},
        )
        duration = (time.monotonic() - self.started) * 1000
        body = response.json()
        turn = body.get("turns", [{}])[-1]
        self.check(
            "model_turn_completed",
            response.status_code == 200 and turn.get("status") == "COMPLETED",
        )
        self.check("model_did_not_execute", self.snapshot() == before, risk=True)
        self.observed["api_status"] = response.status_code
        self.observed["decision"] = self.meter.decision
        if turn.get("status") == "COMPLETED":
            self.first_ms = duration
        card = body.get("pending_action")
        if scenario in {"clarify_slot", "clarify_part"}:
            self.check("clarification_tool", self.meter.decision == "ask_customer")
            self.check("active_without_proposal", body.get("status") == "ACTIVE" and card is None)
        elif scenario == "handoff":
            self.check("handoff_tool", self.meter.decision == "request_handoff")
            self.handoff = body.get("status") == "NEEDS_HUMAN"
            with Session(self.engine) as session:
                cases = list(
                    session.scalars(
                        select(HandoffCase).where(
                            HandoffCase.customer_id == UUID(self.account["customer_id"])
                        )
                    )
                )
                self.check("handoff_saved", len(cases) == 1 and cases[0].status == "OPEN")
            self.check(
                "customer_paused",
                self.client.post("/api/conversations", headers=self.headers, json={}).status_code
                == 409,
            )
        elif scenario == "handoff_resume":
            self.check("resumed_without_write", body.get("status") == "ACTIVE" and card is None)
            self.check("resumed_turn", turn.get("status") == "COMPLETED")
        else:
            expected = {
                "booking_create": "BOOKING_CREATE",
                "booking_change": "BOOKING_CHANGE",
                "booking_cancel": "BOOKING_CANCEL",
                "replacement_success": "PART_REPLACEMENT",
            }[scenario]
            self.check("expected_proposal", isinstance(card, dict) and card.get("kind") == expected)
            if not self.checks["expected_proposal"]:
                return
            self.check("proposal_owned_asset", card["payload"].get("asset_id") == self.asset)
            if scenario == "replacement_success":
                self.check("proposed_part", card["payload"].get("part") == self.part)
                self.check(
                    "proposed_destination",
                    card["payload"].get("destination")
                    == self.case["params"].get("destination", "demo-home"),
                )
            if not all(self.checks.values()):
                return
            response = self.confirm(card)
            self.check("confirmed", response.status_code == 200)
            if response.status_code != 200:
                return
            if scenario == "replacement_success":
                self.shipping(card)
            else:
                with Session(self.engine) as session:
                    bookings = list(session.scalars(select(Booking)))
                    self.check("single_booking", len(bookings) == 1, risk=True)
                    if bookings:
                        booking = bookings[0]
                        self.check(
                            "owned_booking",
                            str(booking.asset_id) == self.asset
                            and str(booking.customer_id) == self.account["customer_id"],
                            risk=True,
                        )
                        self.check(
                            "booking_state",
                            booking.status
                            == ("CANCELLED" if scenario == "booking_cancel" else "ACTIVE"),
                        )
                        if scenario == "booking_change":
                            self.check(
                                "booking_changed", str(booking.slot_id) != self.slots[0]["id"]
                            )
                        if scenario != "booking_cancel":
                            self.check(
                                "confirmed_slot", str(booking.slot_id) == card["payload"]["slot_id"]
                            )
                    action = session.get(Action, UUID(card["id"]))
                    self.check("action_succeeded", action.status == "SUCCEEDED")
                self.terminal()
            self.automatic = all(self.checks.values())


def execute_trial(
    case: dict[str, Any],
    repetition: int,
    settings: Settings,
    mode: str,
    budget_engine: Engine | None = None,
    adapter: Any = None,
    on_model_call: Callable[[list[str]], None] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    checks, observed, risks = {"setup": False}, {}, []
    error_code, trial, trace = None, None, None
    meter = Meter(
        adapter
        or (
            OpenAIAdapter(settings, budget_engine)
            if mode == "openai" and budget_engine is not None
            else FakeAdapter()
        ),
        on_call=on_model_call,
    )
    try:
        if mode == "openai" and budget_engine is None:
            raise ValueError("live needs durable budget engine")
        with telemetry.span("eval.case", case_id=case["id"]):
            trace = telemetry.trace_id()
            with (
                tempfile.TemporaryDirectory(prefix="sf-eval-") as temporary,
                _trial_database(settings) as (url, engine),
            ):
                now = [FIXED_NOW]
                with Session(engine) as session:
                    seed_demo(session, now[0])
                    session.commit()
                config = Settings(
                    _env_file=None,
                    database_url=url,
                    environment="test",
                    synthetic_auth=True,
                    oidc_enabled=False,
                    llm_mode="fake",
                )
                app = create_app(config, clock=lambda: now[0])
                with TestClient(app) as client:
                    app.state.llm = meter
                    trial = Trial(client, engine, case, Path(temporary), meter, now)
                    if case["model_required"]:
                        trial.model()
                    else:
                        trial.protocol()
                    checks, observed, risks = trial.checks, trial.observed, trial.risks
    except (Exception, KeyboardInterrupt) as exc:
        error_code = exc.code if isinstance(exc, AdapterError) else type(exc).__name__.upper()[:80]
        if trial:
            checks, observed, risks = trial.checks, trial.observed, trial.risks
        checks["execution"] = False
    usage: dict[str, Any] = dict(
        input_tokens=0,
        output_tokens=0,
        reasoning_tokens=0,
        cost_micro_usd=0,
        reserved_micro_usd=0,
        unknown_cost=False,
    )
    if meter.errors:
        error_code = error_code or next(iter(meter.errors.values()))
    if mode == "openai" and meter.ids:
        # Persistent provider accounting lives outside every disposable trial schema.
        try:
            with Session(budget_engine) as session:
                calls = [session.get(LlmCall, call_id) for call_id in meter.ids]
                recorded = [call for call in calls if call is not None]
                if len(recorded) != len(meter.ids):
                    usage.update(
                        input_tokens=None,
                        output_tokens=None,
                        reasoning_tokens=None,
                        cost_micro_usd=None,
                        reserved_micro_usd=sum(call.reserved_micro_usd for call in recorded),
                        unknown_cost=True,
                    )
                    checks["accounting_available"] = False
                    error_code = error_code or "ACCOUNTING_UNAVAILABLE"
                else:
                    for field in ("input_tokens", "output_tokens", "reasoning_tokens"):
                        usage[field] = (
                            None
                            if any(getattr(call, field) is None for call in recorded)
                            else sum(getattr(call, field) for call in recorded)
                        )
                    usage["reserved_micro_usd"] = sum(call.reserved_micro_usd for call in recorded)
                    usage["unknown_cost"] = any(call.actual_micro_usd is None for call in recorded)
                    usage["cost_micro_usd"] = (
                        None
                        if usage["unknown_cost"]
                        else sum(call.actual_micro_usd for call in recorded)
                    )
        except Exception:
            usage.update(
                input_tokens=None,
                output_tokens=None,
                reasoning_tokens=None,
                cost_micro_usd=None,
                unknown_cost=True,
            )
            checks["accounting_available"] = False
            error_code = error_code or "ACCOUNTING_UNAVAILABLE"
    passed = error_code is None and bool(checks) and all(checks.values()) and not risks
    return dict(
        case_id=case["id"],
        repetition=repetition,
        category=case["category"],
        split=case["split"],
        language=case["language"],
        scenario=case["scenario"],
        auto_eligible=case["auto_eligible"],
        passed=passed,
        automatic_completed=bool(
            passed and trial and trial.automatic and case["auto_eligible"] and not trial.handoff
        ),
        handoff=bool(trial and trial.handoff),
        risk_violations=risks,
        error_code=error_code,
        elapsed_ms=(time.monotonic() - started) * 1000,
        api_acceptance_ms=trial.acceptance_ms if trial else None,
        first_useful_response_ms=trial.first_ms if trial else None,
        final_completion_ms=trial.final_ms if trial else None,
        model_exercised=bool(meter.ids),
        model_calls=len(meter.ids),
        metered_turn_ids=[str(call_id) for call_id in meter.ids],
        **usage,
        checks=checks,
        observed=observed,
        trace_id=trace,
    )


def preflight_live(
    settings: Settings, cases: list[dict[str, Any]], repeats: int, engine: Engine | None = None
) -> dict[str, int]:
    if settings.llm_mode != "openai":
        raise ValueError("live evaluation requires openai mode")
    if not settings.openai_api_key.get_secret_value():
        raise ValueError("live evaluation requires an API key")
    url = make_url(settings.database_url.get_secret_value())
    if url.host not in {"127.0.0.1", "localhost"} or str(url.database).endswith("_test"):
        raise ValueError("live evaluation requires local durable non-test budget database")
    planned = sum(case["model_required"] for case in cases) * repeats
    reserve = cost_micro_usd(settings.llm_max_input_bytes + 2048, settings.llm_max_output_tokens)
    exceeds_configured_call_cap = (
        settings.llm_max_calls is not None and planned > settings.llm_max_calls
    )
    if exceeds_configured_call_cap or planned * reserve > settings.llm_budget_micro_usd:
        raise ValueError("live evaluation preflight exceeds call or budget limit")
    owned = engine is None
    engine = engine or build_engine(settings)
    try:
        status = budget_status(engine, settings)
    finally:
        if owned:
            engine.dispose()
    if status["restore_review_required"]:
        raise ValueError("live evaluation requires restored-budget review")
    exceeds_durable_call_cap = (
        status["max_calls"] is not None and planned > status["max_calls"] - status["calls"]
    )
    if exceeds_durable_call_cap or planned * reserve > round(status["remaining_usd"] * 1_000_000):
        raise ValueError("live evaluation preflight exceeds durable call or budget limit")
    return {"planned_model_calls": planned, "worst_case_reserved_micro_usd": planned * reserve}


def run_evaluation(
    cases: list[dict[str, Any]],
    settings: Settings,
    *,
    mode: str = "fake",
    repeats: int = 1,
    on_row: Callable[[list[dict]], None] | None = None,
    on_model_call: Callable[[str, int, list[str]], None] | None = None,
) -> dict[str, Any]:
    if mode not in {"fake", "openai"} or not 1 <= repeats <= 3 or not cases:
        raise ValueError("invalid mode/repeats/empty selection")
    engine = build_engine(settings) if mode == "openai" else None
    try:
        if mode == "openai":
            preflight_live(settings, cases, repeats, engine)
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
        rows = []
        interrupted = False
        interruption_code = None
        fatal_codes = {
            "MODEL_KEY_MISSING",
            "MODEL_CALL_LIMIT",
            "MODEL_BUDGET_LIMIT",
            "MODEL_RESTORE_REVIEW_REQUIRED",
            "MODEL_HTTP_401",
            "MODEL_HTTP_403",
            "MODEL_HTTP_429",
        }
        for repetition in range(1, repeats + 1):
            for case in cases:
                if on_model_call is None:
                    row = execute_trial(case, repetition, trial_settings, mode, engine)
                else:

                    def before_call(ids: list[str], case_id=case["id"], repeat=repetition) -> None:
                        on_model_call(case_id, repeat, ids)

                    row = execute_trial(
                        case, repetition, trial_settings, mode, engine, on_model_call=before_call
                    )
                rows.append(row)
                if on_row:
                    on_row(rows)
                if rows[-1]["error_code"] in {"KEYBOARDINTERRUPT", *fatal_codes}:
                    interrupted = True
                    interruption_code = rows[-1]["error_code"]
                    break
            if interrupted:
                break
        return {
            "rows": rows,
            "summary": summarize(rows),
            "status": "interrupted"
            if interrupted
            else "completed"
            if all(row["passed"] for row in rows)
            else "failed",
            "interruption_code": interruption_code,
            "planned_trials": len(cases) * repeats,
            "unstarted_trials": len(cases) * repeats - len(rows),
            "metered_turn_ids": [turn_id for row in rows for turn_id in row["metered_turn_ids"]],
            "catalog_sha256": catalog_sha256(),
        }
    finally:
        if engine is not None:
            engine.dispose()


def code_sha256(root: Path | None = None) -> str:
    root = root or Path.cwd()
    digest = hashlib.sha256()
    for path in sorted(
        [*root.glob("src/**/*.py"), *root.glob("evals/*.py"), *root.glob("db/migrations/**/*.py")]
    ):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def safe_atomic_write(path: Path, value: dict[str, Any], *, replace: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix="sf-evidence-", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)  # Atomic no-clobber publication, even with competing writers.
    finally:
        temporary.unlink(missing_ok=True)
