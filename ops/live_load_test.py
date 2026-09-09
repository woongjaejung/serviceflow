"""Bounded, opt-in live-model HTTP load harness.

The default command is a preflight and never contacts a model provider.  ``--live``
is intentionally required before the harness creates its first model request.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import socket
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from serviceflow.adapters.budget import budget_status, cost_micro_usd
from serviceflow.adapters.llm import AdapterError, ModelDecision, OpenAIAdapter
from serviceflow.api.main import create_app
from serviceflow.db.models import LlmCall
from serviceflow.db.seed import seed_demo
from serviceflow.db.session import build_engine
from serviceflow.settings import Settings

MAX_REQUESTS, MAX_CONCURRENCY = 60, 3
_LOCK_KEY = 294_011_714
_FATAL = {
    "MODEL_KEY_MISSING",
    "MODEL_CALL_LIMIT",
    "MODEL_BUDGET_LIMIT",
    "MODEL_RESTORE_REVIEW_REQUIRED",
    "MODEL_HTTP_401",
    "MODEL_HTTP_403",
    "MODEL_HTTP_429",
}
SCENARIOS = (
    ("owned_assets", "내 제품을 보여 주세요", "get_owned_assets"),
    ("list_slots", "예약 가능한 시간 목록을 보여 주세요", "list_slots"),
    ("missing_time", "내 제품 수리를 예약하고 싶어요.", "ask_customer"),
    (
        "earliest_booking",
        "가장 빠른 예약 가능한 시간으로 예약 제안해 줘.",
        "propose_booking",
    ),
    ("replacement_proposal", "내 필터 부품을 집으로 교체 접수해 줘.", "propose_replacement"),
    ("eligibility", "내 필터 부품의 보증 교체 가능 여부를 확인해 줘.", "check_eligibility"),
)


@dataclass
class LiveRecord:
    index: int
    planned_at: float
    scenario: str = ""
    expected_tool: str = ""
    conversation_id: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    outcome: str = "unstarted"
    status_code: int | None = None
    error_code: str | None = None
    decision: str | None = None
    actual_tool: str | None = None
    turn_status: str | None = None
    turn_id: str | None = None

    @property
    def latency_ms(self) -> float | None:
        return (
            None
            if self.started_at is None or self.ended_at is None
            else round((self.ended_at - self.started_at) * 1000, 3)
        )

    @property
    def queue_ms(self) -> float | None:
        return (
            None
            if self.started_at is None
            else round(max(0, self.started_at - self.planned_at) * 1000, 3)
        )


@dataclass
class MeteredCall:
    turn_id: str
    decision_name: str | None = None
    decision_arguments: dict[str, Any] | None = None
    error_code: str | None = None


class MeteredAdapter:
    """Capture model boundary facts before delegating to the real adapter."""

    def __init__(self, adapter: OpenAIAdapter, progress: Callable[[], None]) -> None:
        self.adapter, self.progress = adapter, progress
        self.lock = threading.Lock()
        self.calls: dict[str, MeteredCall] = {}
        self.inflight = 0
        self.max_inflight = 0

    def decide(
        self, turn_id: UUID, context: dict[str, Any], messages: list[dict[str, str]]
    ) -> ModelDecision:
        key = str(turn_id)
        with self.lock:
            self.calls[key] = MeteredCall(turn_id=key)
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            self.progress()
            decision = self.adapter.decide(turn_id, context, messages)
            with self.lock:
                self.calls[key].decision_name = decision.name
                self.calls[key].decision_arguments = decision.arguments
            return decision
        except AdapterError as exc:
            with self.lock:
                self.calls[key].error_code = exc.code
            raise
        finally:
            with self.lock:
                self.inflight -= 1
            self.progress()


def _percentile(values: list[float], ratio: float = 0.95) -> float | None:
    if not values:
        return None
    return sorted(values)[max(0, int(__import__("math").ceil(len(values) * ratio)) - 1)]


def compute_live_metrics(records: list[LiveRecord]) -> dict[str, Any]:
    from collections import Counter

    status = Counter(str(r.status_code) for r in records if r.status_code is not None)
    errors = Counter((r.error_code or r.outcome) for r in records if r.outcome != "completed")
    latency = [value for r in records if (value := r.latency_ms) is not None]
    queue = [value for r in records if (value := r.queue_ms) is not None]
    return {
        "planned": len(records),
        "http_responses": sum(r.status_code is not None for r in records),
        "completed": sum(r.outcome == "completed" for r in records),
        "valid_useful_responses": sum(r.outcome == "completed" for r in records),
        "failed": sum(r.outcome == "failed" for r in records),
        "unstarted": sum(r.outcome == "unstarted" for r in records),
        "status_histogram": dict(sorted(status.items())),
        "error_histogram": dict(sorted(errors.items())),
        "request_latency_ms": {
            "sample_count": len(latency),
            "p50": _percentile(latency, 0.5),
            "p95": _percentile(latency),
            "p99": _percentile(latency, 0.99),
        },
        "schedule_queue_ms": {"sample_count": len(queue), "p95": _percentile(queue)},
        "first_token_latency": "unavailable: non-streaming Responses API",
    }


def write_private_manifest(output: Path, payload: dict[str, Any]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(output, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _update_manifest(output: Path, payload: dict[str, Any]) -> None:
    temporary = output.with_name(f".{output.name}.{uuid4().hex}.tmp")
    try:
        with open(temporary, "x", encoding="utf-8") as handle:
            os.chmod(temporary, 0o600)
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def _local_url(raw: str) -> URL:
    url = make_url(raw)
    if (
        url.drivername != "postgresql+psycopg"
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or not url.database
    ):
        raise ValueError("live harness requires a local PostgreSQL URL")
    return url


def _workflow_test_url(settings: Settings) -> URL:
    """Keep disposable workflow rows out of the durable shared budget database."""
    base = _local_url(settings.database_url.get_secret_value())
    database = str(base.database)
    return base if database.endswith("_test") else base.set(database=f"{database}_test")


def _scoped(url: URL, schema: str) -> str:
    return url.update_query_dict({"options": f"-csearch_path={schema}"}).render_as_string(
        hide_password=False
    )


def _migrate_seed(url: str) -> list[dict[str, str]]:
    config = Config("alembic.ini")
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            accounts = seed_demo(session, datetime.now(UTC))
            session.commit()
        return [{"token": str(a["token"])} for a in accounts]
    finally:
        engine.dispose()


def _server(app: Any, listener: socket.socket) -> tuple[uvicorn.Server, threading.Thread]:
    server = uvicorn.Server(
        uvicorn.Config(app, fd=listener.fileno(), log_level="critical", access_log=False)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


async def _ready(base_url: str, server: uvicorn.Server) -> None:
    async with httpx.AsyncClient(base_url=base_url, timeout=0.2) as client:
        for _ in range(100):
            if server.started and (await client.get("/health/live")).status_code == 200:
                return
            await asyncio.sleep(0.03)
    raise RuntimeError("loopback server did not become ready")


def _counts(url: str) -> dict[str, int]:
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return {
                name: int(conn.execute(text(f"select count(*) from {name}")).scalar_one())
                for name in (
                    "conversations",
                    "conversation_turns",
                    "bookings",
                    "replacement_records",
                    "outbox_jobs",
                )
            }
    finally:
        engine.dispose()


def _llm_rows(engine: Engine, turn_ids: set[str]) -> list[LlmCall]:
    if not turn_ids:
        return []
    with Session(engine) as session:
        return list(
            session.scalars(
                select(LlmCall).where(LlmCall.id.in_([UUID(value) for value in turn_ids]))
            )
        )


def _preflight_result(
    settings: Settings,
    budget_engine: Engine,
    requests: int,
    output: Path,
    *,
    require_development: bool,
) -> dict[str, Any]:
    valid_bounds = 1 <= requests <= MAX_REQUESTS
    state = budget_status(budget_engine, settings)
    reserve = cost_micro_usd(settings.llm_max_input_bytes + 2048, settings.llm_max_output_tokens)
    remaining_calls = (
        None if settings.llm_max_calls is None else settings.llm_max_calls - state["calls"]
    )
    return {
        "output_exists": output.exists() or output.is_symlink(),
        "key_present": bool(settings.openai_api_key.get_secret_value()),
        "local_development": not require_development or settings.environment == "development",
        "valid_bounds": valid_bounds,
        "restore_review_required": bool(state["restore_review_required"]),
        "remaining_calls": remaining_calls,
        "enough_calls": remaining_calls is None or remaining_calls >= requests,
        "worst_case_reserve_micro_usd": reserve * requests,
        "enough_budget": state["charged_or_reserved_usd"] * 1_000_000 + reserve * requests
        <= settings.llm_budget_micro_usd,
    }


def _preflight_ok(result: dict[str, Any]) -> bool:
    return (
        not result["output_exists"]
        and all(
            result[key]
            for key in (
                "key_present",
                "local_development",
                "valid_bounds",
                "enough_calls",
                "enough_budget",
            )
        )
        and not result["restore_review_required"]
    )


async def run_with_adapter(
    settings: Settings,
    budget_engine: Engine,
    transport: httpx.BaseTransport | None,
    requests: int,
    concurrency: int,
    output: Path,
) -> dict[str, Any]:
    if not 1 <= requests <= MAX_REQUESTS or not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError("requests must be 1..60 and concurrency must be 1..3")
    preflight = _preflight_result(
        settings, budget_engine, requests, output, require_development=False
    )
    if not _preflight_ok(preflight):
        raise ValueError("live preflight refused before output claim or provider call")
    started_utc = datetime.now(UTC).isoformat()
    write_private_manifest(
        output, {"state": "claimed", "planned": requests, "started_utc": started_utc}
    )
    base = _workflow_test_url(settings)
    schema = f"sf_live_load_{uuid4().hex}"
    admin = create_engine(base)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    workflow_url, server, thread = "", None, None
    records = [
        LiveRecord(
            index=i,
            planned_at=time.perf_counter(),
            scenario=SCENARIOS[i % len(SCENARIOS)][0],
            expected_tool=SCENARIOS[i % len(SCENARIOS)][2],
        )
        for i in range(requests)
    ]
    before = budget_status(budget_engine, settings)
    meter: MeteredAdapter | None = None
    cleanup_required = False
    failure_type: str | None = None
    manifest_lock = threading.Lock()
    terminal = False

    def persist_sync() -> None:
        with manifest_lock:
            if terminal:
                return
            with meter.lock if meter else threading.Lock():
                ids = sorted(meter.calls) if meter else []
            _update_manifest(
                output,
                {
                    "state": "running",
                    "started_utc": started_utc,
                    "workflow_schema": schema,
                    "records": [asdict(r) for r in records],
                    "metered_turn_ids": ids,
                },
            )

    try:
        with admin.begin() as conn:
            conn.execute(CreateSchema(schema))
        workflow_url = _scoped(base, schema)
        accounts = _migrate_seed(workflow_url)
        app_settings = Settings(
            _env_file=None,
            database_url=workflow_url,
            environment="test",
            synthetic_auth=True,
            oidc_enabled=False,
            llm_mode="openai",
            openai_api_key=settings.openai_api_key,
            llm_max_calls=settings.llm_max_calls,
            llm_budget_micro_usd=settings.llm_budget_micro_usd,
            llm_max_output_tokens=settings.llm_max_output_tokens,
            llm_max_input_bytes=settings.llm_max_input_bytes,
            llm_timeout_seconds=settings.llm_timeout_seconds,
            model_max_inflight=concurrency,
            request_max_inflight=max(3, concurrency),
            request_rate_per_minute=10000,
            telemetry_enabled=False,
            write_pause_file=str(output.with_suffix(".no-pause")),
        )
        app = create_app(app_settings)
        original_lifespan = app.router.lifespan_context
        meter = MeteredAdapter(
            OpenAIAdapter(settings, budget_engine, transport=transport), persist_sync
        )

        @asynccontextmanager
        async def injected_lifespan(application: Any):
            async with original_lifespan(application):
                application.state.llm = meter
                yield

        app.router.lifespan_context = injected_lifespan
        server, thread = _server(app, listener)
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        await _ready(base_url, server)
        listener.close()
        for record in records:
            record.planned_at = time.perf_counter()
        stop = asyncio.Event()

        async def one(record: LiveRecord) -> None:
            if stop.is_set():
                return
            _, message, expected = SCENARIOS[record.index % len(SCENARIOS)]
            account = accounts[record.index % len(accounts)]
            headers = {"Authorization": f"Bearer {account['token']}"}
            record.started_at = time.perf_counter()
            try:
                async with httpx.AsyncClient(
                    base_url=base_url, timeout=settings.llm_timeout_seconds + 5
                ) as client:
                    created = await client.post("/api/conversations", headers=headers, json={})
                    if created.status_code != 201:
                        record.status_code = created.status_code
                        record.outcome, record.error_code = "failed", "CONVERSATION_HTTP"
                        return
                    cid = created.json()["id"]
                    record.conversation_id = cid
                    response = await client.post(
                        f"/api/conversations/{cid}/messages",
                        headers=headers,
                        json={
                            "message": message,
                            "idempotency_key": f"live-{record.index}-{uuid4()}",
                        },
                    )
                record.status_code = response.status_code
                record.ended_at = time.perf_counter()
                body = (
                    response.json()
                    if response.headers.get("content-type", "").startswith("application/json")
                    else {}
                )
                turns = body.get("turns", []) if isinstance(body, dict) else []
                last = turns[-1] if turns else {}
                record.turn_id = last.get("id") if isinstance(last, dict) else None
                action = last.get("action") if isinstance(last, dict) else None
                record.decision = (action or {}).get("kind") if isinstance(action, dict) else None
                metered = meter.calls.get(record.turn_id or "")
                record.actual_tool = metered.decision_name if metered else None
                record.turn_status = last.get("status")
                valid = (
                    response.status_code == 200
                    and last.get("status") == "COMPLETED"
                    and metered is not None
                    and metered.decision_name == expected
                    and metered.error_code is None
                )
                expected_actions = {
                    "propose_booking": "BOOKING_CREATE",
                    "propose_replacement": "PART_REPLACEMENT",
                }
                if expected in expected_actions:
                    arguments = metered.decision_arguments if metered else None
                    payload = action.get("payload") if isinstance(action, dict) else None
                    payload_matches = (
                        isinstance(arguments, dict)
                        and isinstance(payload, dict)
                        and all(payload.get(key) == value for key, value in arguments.items())
                    )
                    valid = (
                        valid
                        and record.decision == expected_actions[expected]
                        and isinstance(action, dict)
                        and action.get("status") == "NEEDS_CONFIRMATION"
                        and payload_matches
                    )
                else:
                    valid = valid and record.decision is None and bool(last.get("assistant_text"))
                record.outcome = "completed" if valid else "failed"
                record.error_code = None if valid else "TURN_FAILED"
                if metered and metered.error_code in _FATAL:
                    record.error_code = metered.error_code
                    stop.set()
                elif metered is not None and metered.error_code is not None:
                    record.error_code = metered.error_code
                elif metered is None and record.outcome == "failed":
                    record.error_code = "MODEL_OR_CONFIG_REFUSAL"
                    stop.set()
            except (httpx.HTTPError, ValueError, KeyError):
                record.ended_at = time.perf_counter()
                record.outcome = "failed"
                record.error_code = "HTTP_CLIENT_ERROR"
                stop.set()
            except Exception:
                stop.set()
                raise
            finally:
                record.ended_at = record.ended_at or time.perf_counter()
                persist_sync()

        queue: asyncio.Queue[LiveRecord] = asyncio.Queue()
        for record in records:
            queue.put_nowait(record)

        async def worker() -> None:
            while not queue.empty() and not stop.is_set():
                await one(queue.get_nowait())

        results = await asyncio.gather(
            *(worker() for _ in range(concurrency)), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                failure_type = type(result).__name__
                break
    except Exception as exc:
        failure_type = type(exc).__name__
    finally:
        # Drain accepted HTTP work before querying durable charges, even if its client left.
        if server is not None:
            server.should_exit = True
        if thread is not None:
            await asyncio.to_thread(thread.join, settings.llm_timeout_seconds + 15)
            cleanup_required = thread.is_alive()
        if listener.fileno() >= 0:
            listener.close()
        for record in records:
            if record.started_at is not None and record.outcome == "unstarted":
                record.outcome, record.error_code = "failed", "BATCH_INTERRUPTED"
                record.ended_at = time.perf_counter()
        with manifest_lock:
            terminal = True
        with meter.lock if meter else threading.Lock():
            own_ids = set(meter.calls) if meter else set()
        try:
            after = budget_status(budget_engine, settings)
            rows = _llm_rows(budget_engine, own_ids)
            counts = _counts(workflow_url) if workflow_url else {}
        except Exception as exc:
            # Keep the workflow for reconciliation if the database cannot be read.
            partial = {
                "state": "reconciliation_required",
                "acceptance_passed": False,
                "failure_type": type(exc).__name__,
                "started_utc": started_utc,
                "workflow_schema": schema,
                "metered_turn_ids": sorted(own_ids),
                "records": [asdict(r) for r in records],
                "shared_budget_before": before,
                "cost_status": "unavailable; reconcile metered IDs in durable ledger",
            }
            _update_manifest(output, partial)
            admin.dispose()
            return partial
        metrics = compute_live_metrics(records)
        forbidden_clear = all(
            counts.get(name) == 0 for name in ("bookings", "replacement_records", "outbox_jobs")
        )
        ledger_match = {str(row.id) for row in rows} == own_ids
        p95 = metrics["request_latency_ms"]["p95"]
        acceptance_passed = (
            failure_type is None
            and not cleanup_required
            and len(rows) == requests
            and all(row.status == "SUCCEEDED" for row in rows)
            and counts.get("conversations") == requests
            and counts.get("conversation_turns") == requests
            and len(records) == requests
            and metrics["completed"] == requests
            and metrics["failed"] == 0
            and metrics["unstarted"] == 0
            and forbidden_clear
            and ledger_match
            and p95 is not None
            and p95 <= 8000
            and meter is not None
            and meter.max_inflight <= concurrency
        )
        report = {
            "schema_version": 1,
            "state": "cleanup_required"
            if cleanup_required
            else ("failed" if failure_type else "completed"),
            "failure_type": failure_type,
            "started_utc": started_utc,
            "ended_utc": datetime.now(UTC).isoformat(),
            "workflow_schema": schema,
            "metered_turn_ids": sorted(own_ids),
            "model_decisions": [asdict(call) for call in meter.calls.values()] if meter else [],
            "ledger_rows": [
                {
                    "turn_id": str(r.id),
                    "status": r.status,
                    "input_tokens": r.input_tokens,
                    "output_tokens": r.output_tokens,
                    "reasoning_tokens": r.reasoning_tokens,
                    "duration_ms": r.duration_ms,
                    "actual_micro_usd": r.actual_micro_usd,
                    "reserved_micro_usd": r.reserved_micro_usd,
                    "error_code": r.error_code,
                }
                for r in rows
            ],
            "mode": "openai",
            "model": settings.llm_model,
            "reasoning": settings.llm_reasoning_effort,
            "configuration": {"requests": requests, "concurrency": concurrency},
            "code_hash": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "scenario_count": len(SCENARIOS),
            "metrics": metrics,
            "records": [asdict(r) for r in records],
            "database_counts": counts,
            "forbidden_writes_clear": forbidden_clear,
            "llm_calls": {
                "count": len(rows),
                "statuses": {
                    status: sum(row.status == status for row in rows)
                    for status in sorted({row.status for row in rows})
                },
                "input_tokens": sum(row.input_tokens or 0 for row in rows),
                "output_tokens": sum(row.output_tokens or 0 for row in rows),
                "reasoning_tokens": sum(row.reasoning_tokens or 0 for row in rows),
                "unknown_count": sum(row.status == "UNKNOWN" for row in rows),
                "charged_or_reserved_micro_usd": sum(
                    row.actual_micro_usd
                    if row.actual_micro_usd is not None
                    else row.reserved_micro_usd
                    for row in rows
                ),
                "errors": sorted({row.error_code for row in rows if row.error_code}),
            },
            "shared_budget_before": before,
            "shared_budget_after": after,
            "shared_budget_delta": {
                "calls": after["calls"] - before["calls"],
                "micro_usd": round(
                    (after["charged_or_reserved_usd"] - before["charged_or_reserved_usd"])
                    * 1_000_000
                ),
            },
            "p95_target_ms": 8000,
            "p95_within_target": p95 is not None and p95 <= 8000,
            "max_adapter_inflight": meter.max_inflight if meter else 0,
            "ledger_match": ledger_match,
            "acceptance_passed": acceptance_passed,
        }
        try:
            if workflow_url and not cleanup_required:
                with admin.begin() as conn:
                    conn.execute(DropSchema(schema, cascade=True))
        except Exception as exc:
            report["state"] = "cleanup_required"
            report["cleanup_error_type"] = type(exc).__name__
            report["acceptance_passed"] = False
        finally:
            admin.dispose()
            _update_manifest(output, report)
    return report


def _preflight(settings: Settings, requests: int, output: Path) -> dict[str, Any]:
    url = _local_url(settings.database_url.get_secret_value())
    if str(url.database).endswith("_test"):
        raise ValueError("live CLI requires the durable non-test budget database")
    engine = build_engine(settings)
    try:
        result = _preflight_result(settings, engine, requests, output, require_development=True)
        result.update({"live": False, "provider_called": False})
        return result
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--requests", type=int, default=60)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--output", type=Path, default=Path("evidence/live-load.json"))
    args = parser.parse_args()
    if args.requests != 60 or args.concurrency != 3:
        raise SystemExit("live CLI requires exactly 60 requests and concurrency 3")
    settings = Settings(llm_mode="openai")
    if not args.live:
        print(json.dumps(_preflight(settings, args.requests, args.output), indent=2))
        return
    preflight = _preflight(settings, args.requests, args.output)
    if not _preflight_ok(preflight):
        raise SystemExit("live preflight refused; no provider call made")
    engine = build_engine(settings)
    lock = engine.connect()
    try:
        if not lock.execute(
            text("select pg_try_advisory_lock(:key)"), {"key": _LOCK_KEY}
        ).scalar_one():
            raise SystemExit("another live batch holds the budget lock")
        report = asyncio.run(
            run_with_adapter(settings, engine, None, args.requests, args.concurrency, args.output)
        )
        print(json.dumps(report, indent=2))
        if not report["acceptance_passed"]:
            raise SystemExit(1)
    finally:
        lock.close()
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(
            f"Live harness stopped: {type(exc).__name__}; inspect the private report"
        ) from None
