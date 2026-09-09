"""Bounded, local-only HTTP load harness for the synthetic ServiceFlow demo.

It deliberately owns one PostgreSQL schema and one Uvicorn child process.  It
never reads dotenv files, starts no remote target, and only uses the fake LLM.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import socket
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://serviceflow:serviceflow_local_only@127.0.0.1:55432/serviceflow_test"
)
DEFAULT_MAX_SECONDS = 600
DEFAULT_MAX_RATE = 100
DEFAULT_CONCURRENCY = 64
HARNESS_RATE_LIMIT = 10_000


@dataclass(frozen=True)
class RequestRecord:
    planned_at: float
    started_at: float | None
    ended_at: float | None
    endpoint: str
    outcome: str
    status_code: int | None = None
    error_code: str | None = None

    @property
    def scheduler_lag_ms(self) -> float | None:
        return (
            None
            if self.started_at is None
            else max(0.0, (self.started_at - self.planned_at) * 1000)
        )

    @property
    def latency_ms(self) -> float | None:
        if self.started_at is None or self.ended_at is None:
            return None
        return (self.ended_at - self.started_at) * 1000

    @property
    def end_to_end_ms(self) -> float | None:
        return None if self.ended_at is None else (self.ended_at - self.planned_at) * 1000


def percentile(values: list[float], ratio: float) -> float | None:
    """Nearest-rank percentile: rank ceil(sample_count * ratio), one-indexed."""
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * ratio) - 1))
    return round(ordered[index], 3)


def compute_metrics(
    records: list[RequestRecord], planned: int, elapsed_seconds: float
) -> dict[str, object]:
    """Use every planned row as the denominator; never hide late or failed work."""
    completed = [record for record in records if record.outcome == "completed"]
    status_histogram = Counter(
        str(record.status_code) for record in records if record.status_code is not None
    )
    error_histogram = Counter(
        record.error_code or record.outcome for record in records if record.outcome != "completed"
    )
    timed = [record for record in records if record.ended_at is not None]
    latency = [value for record in timed if (value := record.latency_ms) is not None]
    end_to_end = [value for record in timed if (value := record.end_to_end_ms) is not None]
    scheduler_lag = [value for record in records if (value := record.scheduler_lag_ms) is not None]
    non_model_latency = [
        value
        for record in timed
        if record.endpoint != "POST /api/conversations/{id}/messages"
        and (value := record.latency_ms) is not None
    ]

    def distribution(values: list[float]) -> dict[str, float | int | None]:
        return {
            "sample_count": len(values),
            "p50": percentile(values, 0.50),
            "p95": percentile(values, 0.95),
            "p99": percentile(values, 0.99),
        }

    return {
        "planned": planned,
        "recorded": len(records),
        "completed": len(completed),
        "failed": sum(record.outcome == "failed" for record in records),
        "dropped": sum(record.outcome == "dropped" for record in records),
        "late": sum((record.scheduler_lag_ms or 0) > 0 for record in records),
        "missing": max(0, planned - len(records)),
        "actual_throughput_rps": round(len(completed) / elapsed_seconds, 3)
        if elapsed_seconds
        else 0.0,
        "latency_ms": distribution(latency),
        "end_to_end_ms": distribution(end_to_end),
        "scheduler_lag_ms": distribution(scheduler_lag),
        "non_model_latency_ms": distribution(non_model_latency),
        "status_histogram": dict(sorted(status_histogram.items())),
        "error_histogram": dict(sorted(error_histogram.items())),
    }


def _local_test_url(raw_url: str) -> URL:
    url = make_url(raw_url)
    if url.drivername != "postgresql+psycopg" or url.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("load harness accepts only a local PostgreSQL URL")
    if not url.database or not url.database.endswith("_test"):
        raise ValueError("load harness requires a database whose name ends in _test")
    return url


def _scoped_url(url: URL, schema: str) -> str:
    return url.update_query_dict({"options": f"-csearch_path={schema}"}).render_as_string(
        hide_password=False
    )


def _migrate_and_seed(database_url: str) -> list[dict[str, str]]:
    from serviceflow.db.seed import seed_demo  # type: ignore[import-untyped]

    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    try:
        with Session(engine) as session:
            accounts = seed_demo(session, datetime(2026, 9, 7, tzinfo=UTC))
            session.commit()
        return [
            {"token": str(account["token"]), "subject": str(account["subject"])}
            for account in accounts
        ]
    finally:
        engine.dispose()


def _reserve_listener() -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    return listener


def _start_server(
    database_url: str, listener: socket.socket, write_pause_file: Path
) -> subprocess.Popen[str]:
    command_line = [
        sys.executable,
        str(Path(__file__).resolve()),
        "_serve",
        "--fd",
        str(listener.fileno()),
    ]
    process = subprocess.Popen(
        command_line,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        pass_fds=(listener.fileno(),),
        stdin=subprocess.PIPE,
        text=True,
    )
    assert process.stdin is not None
    process.stdin.write(
        json.dumps({"database_url": database_url, "write_pause_file": str(write_pause_file)}) + "\n"
    )
    process.stdin.close()
    return process


async def _wait_ready(base_url: str, process: subprocess.Popen[str]) -> None:
    async with httpx.AsyncClient(base_url=base_url, timeout=0.5) as client:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("dedicated load-test server exited before becoming ready")
            try:
                if (await client.get("/health/live")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.05)
    raise RuntimeError("dedicated load-test server did not become ready")


async def _precreate_conversations(
    client: httpx.AsyncClient, accounts: list[dict[str, str]]
) -> list[str]:
    ids: list[str] = []
    for account in accounts:
        response = await client.post(
            "/api/conversations", headers={"Authorization": f"Bearer {account['token']}"}, json={}
        )
        response.raise_for_status()
        ids.append(str(response.json()["id"]))
    return ids


def _request_spec(
    index: int, accounts: list[dict[str, str]], conversation_ids: list[str]
) -> tuple[str, str, dict[str, str], dict[str, str] | None]:
    account = accounts[index % len(accounts)]
    headers = {"Authorization": f"Bearer {account['token']}"}
    phase = index % 10
    if phase < 4:
        return "GET /api/assets", "/api/assets", headers, None
    if phase < 8:
        return "GET /api/slots", "/api/slots", headers, None
    if phase == 8:
        return "POST /api/conversations", "/api/conversations", headers, {}
    conversation_id = conversation_ids[index % len(conversation_ids)]
    return (
        "POST /api/conversations/{id}/messages",
        f"/api/conversations/{conversation_id}/messages",
        headers,
        {
            "message": "Please check my synthetic service request.",
            "idempotency_key": f"load-{index}",
        },
    )


async def _run_arrivals(
    base_url: str,
    *,
    rate: int,
    duration: int,
    concurrency: int,
    accounts: list[dict[str, str]],
    conversation_ids: list[str],
) -> tuple[list[RequestRecord], bool]:
    planned = rate * duration
    origin = time.perf_counter()
    semaphore = asyncio.Semaphore(concurrency)
    records: list[RequestRecord] = []

    async def one(index: int) -> None:
        planned_at = origin + index / rate
        endpoint, path, headers, payload = _request_spec(index, accounts, conversation_ids)
        started: float | None = None
        try:
            delay = planned_at - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            async with semaphore:
                started = time.perf_counter()
                response = await client.request(
                    "POST" if payload is not None else "GET", path, headers=headers, json=payload
                )
                ended = time.perf_counter()
                application_failed = False
                if path.endswith("/messages") and response.is_success:
                    try:
                        turns = response.json().get("turns", [])
                        application_failed = not turns or turns[-1].get("status") != "COMPLETED"
                    except (TypeError, ValueError, json.JSONDecodeError):
                        application_failed = True
                records.append(
                    RequestRecord(
                        planned_at,
                        started,
                        ended,
                        endpoint,
                        "failed" if application_failed or not response.is_success else "completed",
                        response.status_code,
                        (
                            "APPLICATION_TURN_FAILED"
                            if application_failed
                            else None
                            if response.is_success
                            else f"HTTP_{response.status_code}"
                        ),
                    )
                )
        except asyncio.CancelledError:
            records.append(
                RequestRecord(planned_at, None, None, endpoint, "dropped", error_code="CANCELLED")
            )
        except Exception as exc:
            records.append(
                RequestRecord(
                    planned_at,
                    started,
                    time.perf_counter(),
                    endpoint,
                    "failed",
                    None,
                    type(exc).__name__,
                )
            )

    timeout = httpx.Timeout(30.0)
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    tasks: list[asyncio.Task[None]] = []
    interrupted = False
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=timeout, limits=limits) as client:
            tasks = [asyncio.create_task(one(index)) for index in range(planned)]
            async with asyncio.timeout(duration + 30):
                await asyncio.gather(*tasks)
    except (asyncio.CancelledError, TimeoutError):
        interrupted = True
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=30)
            except TimeoutError:
                pass
        represented = {record.planned_at for record in records}
        for index in range(planned):
            planned_at = origin + index / rate
            if planned_at not in represented:
                endpoint, _, _, _ = _request_spec(index, accounts, conversation_ids)
                records.append(
                    RequestRecord(
                        planned_at,
                        None,
                        None,
                        endpoint,
                        "dropped",
                        error_code="CANCELLED",
                    )
                )
    return records, interrupted


def _db_counts(database_url: str) -> dict[str, int]:
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            counts = {
                name: int(connection.execute(text(f"SELECT count(*) FROM {name}")).scalar_one())
                for name in ("conversations", "llm_calls", "bookings")
            }
            counts["conversation_turns"] = int(
                connection.execute(text("SELECT count(*) FROM conversation_turns")).scalar_one()
            )
            for status in ("COMPLETED", "FAILED", "PROCESSING"):
                counts[f"conversation_turns_{status.lower()}"] = int(
                    connection.execute(
                        text("SELECT count(*) FROM conversation_turns WHERE status = :status"),
                        {"status": status},
                    ).scalar_one()
                )
            return counts
    finally:
        engine.dispose()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _runtime_hashes() -> dict[str, str]:
    source = Path("src/serviceflow")
    aggregate = hashlib.sha256()
    for path in sorted(source.rglob("*.py")):
        aggregate.update(path.relative_to(source).as_posix().encode())
        aggregate.update(path.read_bytes())
    return {
        "harness": _sha256(Path(__file__)),
        "serviceflow_src": aggregate.hexdigest(),
        "uv_lock": _sha256(Path("uv.lock")),
    }


def _write_report(output: Path, report: dict[str, object]) -> None:
    """Publish once: hard-linking is exclusive, so an existing report is never replaced."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.parent / f".{output.name}.{uuid4().hex}.tmp"
    try:
        with open(temporary, "x", encoding="utf-8") as handle:
            os.chmod(temporary, 0o600)
            handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        os.link(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


async def run_load(
    *, database_url: str, rate: int, duration: int, concurrency: int, output: Path
) -> dict[str, object]:
    if not (
        1 <= rate <= DEFAULT_MAX_RATE
        and 1 <= duration <= DEFAULT_MAX_SECONDS
        and 16 <= concurrency <= DEFAULT_CONCURRENCY
    ):
        raise ValueError(
            "rate, duration, or concurrency is outside the bounded local harness limits"
        )
    if output.exists() or output.is_symlink():
        raise ValueError("output already exists")
    base = _local_test_url(database_url)
    schema = f"sf_load_{uuid4().hex}"
    pause_path = (Path.cwd() / ".local" / f"load-pause-{uuid4().hex}").resolve()
    started_wall = datetime.now(UTC).isoformat()
    planned = rate * duration
    expected_creates = sum(index % 10 == 8 for index in range(planned))
    expected_messages = sum(index % 10 == 9 for index in range(planned))
    admin = create_engine(base)
    listener = _reserve_listener()
    process: subprocess.Popen[str] | None = None
    schema_created = False
    try:
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
        schema_created = True
        scoped = _scoped_url(base, schema)
        accounts = _migrate_and_seed(scoped)
        if len(accounts) < 40:
            raise RuntimeError("load harness requires 40 synthetic credentials")
        process = _start_server(scoped, listener, pause_path)
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        await _wait_ready(base_url, process)
        listener.close()
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
            budget_before = (
                await client.get(
                    "/api/llm/status", headers={"Authorization": f"Bearer {accounts[0]['token']}"}
                )
            ).json()
            if budget_before["mode"] != "fake":
                raise RuntimeError("load harness requires fake LLM mode")
            conversation_ids = await _precreate_conversations(client, accounts)
        started = time.perf_counter()
        records, interrupted = await _run_arrivals(
            base_url,
            rate=rate,
            duration=duration,
            concurrency=concurrency,
            accounts=accounts,
            conversation_ids=conversation_ids,
        )
        elapsed = time.perf_counter() - started
        async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
            budget_after = (
                await client.get(
                    "/api/llm/status", headers={"Authorization": f"Bearer {accounts[0]['token']}"}
                )
            ).json()
        metrics = compute_metrics(records, planned, elapsed)
        database_counts = _db_counts(scoped)
        expected_database_counts = {
            "conversations": len(accounts) + expected_creates,
            "conversation_turns": expected_messages,
            "conversation_turns_completed": expected_messages,
            "conversation_turns_failed": 0,
            "conversation_turns_processing": 0,
            "llm_calls": 0,
            "bookings": 0,
        }
        runtime_hashes = _runtime_hashes()
        report: dict[str, object] = {
            "schema_version": 1,
            "code_hash": runtime_hashes["harness"],
            "runtime_hashes": runtime_hashes,
            "scenario": {
                "name": "mixed_local_fake",
                "mix": {
                    "GET /api/assets": "40%",
                    "GET /api/slots": "40%",
                    "POST /api/conversations": "10%",
                    "POST message": "10%",
                },
            },
            "settings": {
                "environment": "test",
                "synthetic_auth": True,
                "oidc_enabled": False,
                "llm_mode": "fake",
                "dotenv": False,
                "request_rate_per_minute": HARNESS_RATE_LIMIT,
                "write_pause_file": str(pause_path),
                "credential_count": len(accounts),
                "concurrency": concurrency,
                "rate_rps": rate,
                "duration_seconds": duration,
            },
            "measurement_definitions": {
                "percentile_method": "nearest-rank: ceil(sample_count * percentile)",
                "latency_ms": "HTTP request start to response end; includes timed failures",
                "end_to_end_ms": "scheduled arrival to response end; includes timed failures",
                "scheduler_lag_ms": "scheduled arrival to HTTP request start",
                "denominator": "all planned requests, including failed and dropped rows",
                "non_model_latency_ms": (
                    "GET assets/slots and POST conversation creation; excludes only POST message"
                ),
            },
            "started_at": started_wall,
            "elapsed_seconds": round(elapsed, 3),
            "interrupted": interrupted,
            "metrics": metrics,
            "budget_before": budget_before,
            "budget_after": budget_after,
            "budget_unchanged": budget_before == budget_after,
            "database_counts": database_counts,
            "expected_database_counts": expected_database_counts,
            "database_counts_match": database_counts == expected_database_counts,
            "records": [asdict(record) for record in records],
        }
        _write_report(output, report)
        non_model_p95 = metrics["non_model_latency_ms"]["p95"]  # type: ignore[index]
        if (
            metrics["failed"]
            or metrics["dropped"]
            or metrics["missing"]
            or interrupted
            or not report["budget_unchanged"]
            or not report["database_counts_match"]
            or (non_model_p95 is not None and non_model_p95 > 500)
        ):
            raise RuntimeError("load acceptance threshold failed; report was written")
        return report
    finally:
        if listener.fileno() >= 0:
            listener.close()
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if schema_created:
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


def _serve(fd: int) -> None:
    import uvicorn

    from serviceflow.api.main import create_app  # type: ignore[import-untyped]
    from serviceflow.settings import Settings  # type: ignore[import-untyped]

    child_config = json.loads(sys.stdin.readline())
    database_url = child_config.get("database_url")
    write_pause_file = child_config.get("write_pause_file")
    if not isinstance(database_url, str) or not isinstance(write_pause_file, str):
        raise SystemExit("server configuration is invalid")
    settings = Settings(
        database_url=database_url,
        environment="test",
        synthetic_auth=True,
        oidc_enabled=False,
        llm_mode="fake",
        telemetry_enabled=False,
        write_pause_file=write_pause_file,
        _env_file=None,
        request_rate_per_minute=HARNESS_RATE_LIMIT,
    )
    uvicorn.run(create_app(settings), fd=fd, log_level="warning")


def main() -> None:
    parser = argparse.ArgumentParser(description="Bounded local ServiceFlow HTTP load harness")
    parser.add_argument("--rate", type=int, default=10)
    parser.add_argument("--duration", type=int, default=300)
    parser.add_argument("--concurrency", type=int, default=64)
    parser.add_argument("--database-url", default=DEFAULT_DATABASE_URL)
    parser.add_argument("--output", type=Path, default=Path("evidence/s6-load.json"))
    parser.add_argument("_mode", nargs="?")
    parser.add_argument("--fd", type=int)
    args = parser.parse_args()
    if args._mode == "_serve":
        if args.fd is None:
            raise SystemExit("server file descriptor is required")
        _serve(args.fd)
        return
    try:
        asyncio.run(
            run_load(
                database_url=args.database_url,
                rate=args.rate,
                duration=args.duration,
                concurrency=args.concurrency,
                output=args.output,
            )
        )
    except Exception as exc:
        print(f"load harness failed: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
