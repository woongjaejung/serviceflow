"""Private local PostgreSQL/SQLite backup and isolated recovery drill.

This tool never loads a .env file. It only talks to the local Docker Compose
PostgreSQL service and never targets a pre-existing restore database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, func, inspect, select, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from serviceflow.adapters.budget import RESTORE_LOCK_ID, lock_restored_budget
from serviceflow.adapters.shipping import HttpShippingAdapter
from serviceflow.api.main import create_app
from serviceflow.db.auth_models import AuthPrincipal, AuthSession
from serviceflow.db.models import (
    Booking,
    Confirmation,
    Inventory,
    LlmBudget,
    OutboxJob,
    ReplacementRecord,
)
from serviceflow.db.seed import seed_demo
from serviceflow.db.session import SCHEMA_REVISION
from serviceflow.settings import Settings
from serviceflow.simulators.shipping import create_app as create_shipping_app
from serviceflow.worker.jobs import run_once

COMPOSE = ("docker", "compose", "-f", "ops/compose.yaml", "exec", "-T", "db")
LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 55432
LOCAL_USER = "serviceflow"
DATABASE_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
SCHEMA_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
TABLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
RESTORE_RE = re.compile(r"^serviceflow_restore_[0-9a-f]{32}$")
ARCHIVE = "app.pg.dump"
SHIPPING = "shipping.sqlite3"
MANIFEST = "manifest.json"


class RecoveryError(RuntimeError):
    """Safe fixed-code failure for backup and restore commands."""


def _fail(code: str) -> None:
    raise RecoveryError(code)


def _private_directory(path: Path) -> None:
    _safe_parent(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    path.chmod(0o700)


def _safe_parent(path: Path) -> None:
    """Reject an existing symbolic-link ancestor before creating or writing output."""
    candidate = path.parent.absolute()
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    for parent in (candidate, *candidate.parents):
        if parent.is_symlink():
            _fail("UNSAFE_OUTPUT_PATH")


def _write_private_json_exclusive(path: Path, value: dict[str, Any]) -> None:
    _safe_parent(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{uuid4().hex}.tmp"
    try:
        with os.fdopen(
            os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as destination:
            destination.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
        os.link(temporary, path)
    except FileExistsError:
        _fail("OUTPUT_EXISTS")
    finally:
        temporary.unlink(missing_ok=True)


def _safe_name(value: str, expression: re.Pattern[str]) -> str:
    if not expression.fullmatch(value):
        _fail("INVALID_NAME")
    return value


def _url(database: str, schema: str | None = None) -> URL:
    _safe_name(database, DATABASE_RE)
    options = f"-csearch_path={schema}" if schema is not None else ""
    return URL.create(
        "postgresql+psycopg",
        username=LOCAL_USER,
        password="serviceflow_local_only",
        host=LOCAL_HOST,
        port=LOCAL_PORT,
        database=database,
        query={"options": options} if options else {},
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(args: list[str], *, stdin: Any = None, stdout: Any = None) -> None:
    result = subprocess.run(args, stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, check=False)
    if result.returncode != 0:
        _fail("POSTGRES_COMMAND_FAILED")


def _dump(database: str, schema: str, destination: Path) -> None:
    with destination.open("xb") as output:
        _run(
            [
                *COMPOSE,
                "pg_dump",
                "-U",
                LOCAL_USER,
                "-Fc",
                "--no-owner",
                "--no-privileges",
                f"--schema={schema}",
                database,
            ],
            stdout=output,
        )


def _snapshot_sqlite(source: Path, destination: Path) -> None:
    if not source.is_file() or source.is_symlink():
        _fail("INVALID_SHIPPING_PATH")
    try:
        with sqlite3.connect(source) as read_db, sqlite3.connect(destination) as write_db:
            read_db.backup(write_db)
    except sqlite3.Error:
        _fail("SQLITE_BACKUP_FAILED")
    destination.chmod(0o600)


def database_counts(database: str, schema: str) -> dict[str, int]:
    """Read counts only; identifiers come from PostgreSQL reflection, never user SQL."""
    _safe_name(database, DATABASE_RE)
    _safe_name(schema, SCHEMA_RE)
    engine = create_engine(_url(database))
    try:
        names = inspect(engine).get_table_names(schema=schema)
        with engine.connect() as connection:
            return {
                name: int(
                    connection.execute(
                        text(f'SELECT COUNT(*) FROM "{schema}"."{name}"')
                    ).scalar_one()
                )
                for name in sorted(names)
            }
    finally:
        engine.dispose()


def database_revision(database: str, schema: str) -> str:
    _safe_name(database, DATABASE_RE)
    _safe_name(schema, SCHEMA_RE)
    engine = create_engine(_url(database, schema))
    try:
        with engine.connect() as connection:
            revisions = (
                connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
            )
        if len(revisions) != 1 or not isinstance(revisions[0], str):
            _fail("SCHEMA_REVISION_INVALID")
        return revisions[0]
    finally:
        engine.dispose()


def _file_record(path: Path) -> dict[str, Any]:
    return {"sha256": _sha256(path), "bytes": path.stat().st_size, "mode": "0600"}


def create_backup(
    output_dir: Path,
    shipping_path: Path,
    *,
    database: str = "serviceflow",
    schema: str = "public",
    quiesced: bool = False,
) -> dict[str, Any]:
    """Create a new private backup directory. Caller must have quiesced writers."""
    if not quiesced:
        _fail("QUIESCED_REQUIRED")
    _safe_name(database, DATABASE_RE)
    _safe_name(schema, SCHEMA_RE)
    if output_dir.exists() or output_dir.is_symlink():
        _fail("OUTPUT_EXISTS")
    _private_directory(output_dir)
    try:
        archive, shipping = output_dir / ARCHIVE, output_dir / SHIPPING
        _dump(database, schema, archive)
        archive.chmod(0o600)
        _snapshot_sqlite(shipping_path, shipping)
        revision = database_revision(database, schema)
        if revision != SCHEMA_REVISION:
            _fail("SCHEMA_REVISION_MISMATCH")
        manifest = {
            "format": 1,
            "schema_revision": revision,
            "created_at": datetime.now(UTC).isoformat(),
            "database": database,
            "schema": schema,
            "files": {ARCHIVE: _file_record(archive), SHIPPING: _file_record(shipping)},
            "table_counts": database_counts(database, schema),
        }
        manifest_path = output_dir / MANIFEST
        manifest_path.write_text(
            json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        manifest_path.chmod(0o600)
        return manifest
    except Exception:
        shutil.rmtree(output_dir, ignore_errors=True)
        raise


def validate_manifest(backup_dir: Path) -> dict[str, Any]:
    """Reject traversal, links, corrupted files, and unsupported backup formats."""
    if not backup_dir.is_dir() or backup_dir.is_symlink():
        _fail("INVALID_BACKUP_DIRECTORY")
    _safe_parent(backup_dir)
    root = backup_dir.resolve()
    manifest_path = backup_dir / MANIFEST
    if not manifest_path.is_file() or manifest_path.is_symlink():
        _fail("MANIFEST_INVALID")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _fail("MANIFEST_INVALID")
    if not isinstance(manifest, dict) or manifest.get("format") != 1:
        _fail("MANIFEST_INVALID")
    if manifest.get("schema_revision") != SCHEMA_REVISION:
        _fail("SCHEMA_REVISION_MISMATCH")
    created_at = manifest.get("created_at")
    if not isinstance(created_at, str):
        _fail("MANIFEST_INVALID")
    try:
        snapshot_time = datetime.fromisoformat(created_at)
    except ValueError:
        _fail("MANIFEST_INVALID")
    if snapshot_time.tzinfo is None or snapshot_time > datetime.now(UTC) + timedelta(minutes=5):
        _fail("MANIFEST_INVALID")
    database, schema = manifest.get("database"), manifest.get("schema")
    if not isinstance(database, str) or not isinstance(schema, str):
        _fail("MANIFEST_INVALID")
    _safe_name(database, DATABASE_RE)
    _safe_name(schema, SCHEMA_RE)
    table_counts = manifest.get("table_counts")
    if (
        not isinstance(table_counts, dict)
        or not table_counts
        or "alembic_version" not in table_counts
        or any(
            not isinstance(name, str)
            or not TABLE_RE.fullmatch(name)
            or type(count) is not int
            or count < 0
            for name, count in table_counts.items()
        )
    ):
        _fail("MANIFEST_INVALID")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != {ARCHIVE, SHIPPING}:
        _fail("MANIFEST_INVALID")
    for name, expected in files.items():
        if not isinstance(expected, dict) or "/" in name or name != Path(name).name:
            _fail("MANIFEST_INVALID")
        path = backup_dir / name
        if path.is_symlink() or not path.is_file() or root not in path.resolve().parents:
            _fail("UNSAFE_BACKUP_PATH")
        if expected.get("sha256") != _sha256(path) or expected.get("bytes") != path.stat().st_size:
            _fail("CHECKSUM_MISMATCH")
    return manifest


def _create_restore_database(name: str) -> None:
    if not RESTORE_RE.fullmatch(name):
        _fail("UNSAFE_RESTORE_TARGET")
    _run(
        [
            *COMPOSE,
            "psql",
            "-U",
            LOCAL_USER,
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f'CREATE DATABASE "{name}"',
        ]
    )


def _drop_restore_database(name: str) -> None:
    if RESTORE_RE.fullmatch(name):
        _run(
            [
                *COMPOSE,
                "psql",
                "-U",
                LOCAL_USER,
                "-d",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                f'DROP DATABASE IF EXISTS "{name}"',
            ]
        )


def _prepare_empty_restore_database(name: str, schema: str) -> None:
    """A new PostgreSQL database already has public; remove it only on our generated target."""
    if schema != "public" or not RESTORE_RE.fullmatch(name):
        return
    _run(
        [
            *COMPOSE,
            "psql",
            "-U",
            LOCAL_USER,
            "-d",
            name,
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "DROP SCHEMA public CASCADE",
        ]
    )


def restore_backup(backup_dir: Path, target_database: str) -> tuple[dict[str, Any], dict[str, int]]:
    """Restore a validated archive to one freshly created generated database only."""
    if not RESTORE_RE.fullmatch(target_database):
        _fail("UNSAFE_RESTORE_TARGET")
    manifest = validate_manifest(backup_dir)
    _create_restore_database(target_database)
    try:
        _prepare_empty_restore_database(target_database, manifest["schema"])
        with (backup_dir / ARCHIVE).open("rb") as archive:
            _run(
                [
                    *COMPOSE,
                    "pg_restore",
                    "-U",
                    LOCAL_USER,
                    "-d",
                    target_database,
                    "--no-owner",
                    "--no-privileges",
                    "--exit-on-error",
                    "--single-transaction",
                ],
                stdin=archive,
            )
        counts = database_counts(target_database, manifest["schema"])
        if counts != manifest["table_counts"]:
            _fail("RESTORE_COUNT_MISMATCH")
        if database_revision(target_database, manifest["schema"]) != manifest["schema_revision"]:
            _fail("RESTORE_REVISION_MISMATCH")
        return manifest, counts
    except Exception:
        _drop_restore_database(target_database)
        raise


def _copy_shipping_snapshot(backup_dir: Path, shipping_output: Path) -> None:
    _safe_parent(shipping_output)
    if shipping_output.exists() or shipping_output.is_symlink():
        _fail("OUTPUT_EXISTS")
    shipping_output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    created = False
    try:
        descriptor = os.open(shipping_output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        with (
            os.fdopen(descriptor, "wb") as destination,
            (backup_dir / SHIPPING).open("rb") as source,
        ):
            shutil.copyfileobj(source, destination)
    except Exception:
        if created:
            shipping_output.unlink(missing_ok=True)
        raise


def _restored_reconciliation(engine, shipping_path: Path) -> dict[str, int | bool]:
    with sqlite3.connect(shipping_path) as database:
        receipt_rows = database.execute("SELECT key, result FROM receipts").fetchall()
    receipts = {
        key: json.loads(result)
        for key, result in receipt_rows
        if isinstance(key, str) and isinstance(result, str)
    }
    with Session(engine) as session:
        pairs = session.execute(
            select(OutboxJob, ReplacementRecord).join(
                ReplacementRecord, ReplacementRecord.id == OutboxJob.replacement_id
            )
        ).all()
    final = [pair for pair in pairs if pair[0].status == "DONE"]
    outstanding = [pair for pair in pairs if pair[0].status != "DONE"]
    reconciled = all(
        (
            replacement.status == "SUCCEEDED"
            and replacement.external_id is not None
            and receipts.get(f"{job.tenant_id}:{job.action_id}", {}).get("status") == "ACCEPTED"
            and receipts.get(f"{job.tenant_id}:{job.action_id}", {}).get("external_id")
            == replacement.external_id
        )
        or (
            replacement.status == "FAILED"
            and receipts.get(f"{job.tenant_id}:{job.action_id}", {}).get("status") == "REJECTED"
        )
        for job, replacement in final
    )
    return {
        "external_receipts": len(receipts),
        "final_replacements_reconciled": reconciled,
        "outstanding_outbox": len(outstanding),
    }


def restore_application_backup(
    backup_dir: Path, target_database: str, shipping_output: Path
) -> dict[str, Any]:
    """Restore only into a generated DB and new private SQLite path; never dispatch jobs."""
    _safe_parent(shipping_output)
    if shipping_output.exists() or shipping_output.is_symlink():
        _fail("OUTPUT_EXISTS")
    started = time.monotonic()
    manifest, counts = restore_backup(backup_dir, target_database)
    snapshot_time = datetime.fromisoformat(manifest["created_at"])
    engine = create_engine(_url(target_database, manifest["schema"]))
    shipping_created = False
    try:
        lock_restored_budget(engine)
        with Session(engine) as session, session.begin():
            invalidated = session.execute(delete(AuthSession)).rowcount
        _copy_shipping_snapshot(backup_dir, shipping_output)
        shipping_created = True
        reconciliation = _restored_reconciliation(engine, shipping_output)
        if not reconciliation["final_replacements_reconciled"]:
            _fail("RECEIPT_RECONCILIATION_FAILED")
        return {
            "budget_review_required": True,
            "schema_revision": manifest["schema_revision"],
            "table_counts": counts,
            "invalidated_auth_sessions": invalidated,
            "snapshot_age_seconds": round(
                max(0.0, (datetime.now(UTC) - snapshot_time).total_seconds()), 3
            ),
            "restore_elapsed_seconds": round(time.monotonic() - started, 3),
            **reconciliation,
            "dispatch_performed": False,
        }
    except Exception:
        engine.dispose()
        _drop_restore_database(target_database)
        if shipping_created:
            shipping_output.unlink(missing_ok=True)
        raise
    finally:
        engine.dispose()


@contextmanager
def _simulator(path: Path, mode: str, port: int) -> Iterator[None]:
    environment = {
        "SERVICEFLOW_SHIPPING_STATE_PATH": str(path),
        "SERVICEFLOW_SHIPPING_FAULT": mode,
    }
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "serviceflow.simulators.shipping:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        with httpx.Client(trust_env=False, timeout=1) as client:
            for _ in range(50):
                try:
                    if client.get(f"http://127.0.0.1:{port}/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                _fail("SIMULATOR_UNAVAILABLE")
        yield
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _verify_public_schema_restore(work: Path) -> None:
    """Prove a public-schema archive restores into a fresh generated private database."""
    fixture_database = f"serviceflow_restore_{uuid4().hex}"
    target_database = f"serviceflow_restore_{uuid4().hex}"
    fixture_created = False
    target_created = False
    try:
        _create_restore_database(fixture_database)
        fixture_created = True
        config = Config("alembic.ini")
        config.attributes["database_url"] = _url(fixture_database).render_as_string(
            hide_password=False
        )
        command.upgrade(config, "head")
        shipping = work / "public-schema-shipping.sqlite3"
        create_shipping_app(path=shipping)
        backup_dir = work / "public-schema-backup"
        manifest = create_backup(
            backup_dir,
            shipping,
            database=fixture_database,
            schema="public",
            quiesced=True,
        )
        restored, counts = restore_backup(backup_dir, target_database)
        target_created = True
        if restored["schema"] != "public" or counts != manifest["table_counts"]:
            _fail("PUBLIC_SCHEMA_RESTORE_MISMATCH")
    finally:
        if target_created:
            _drop_restore_database(target_database)
        if fixture_created:
            _drop_restore_database(fixture_database)


def run_drill(output: Path) -> dict[str, Any]:
    """Exercise loss-after-accept recovery using only a new test schema and generated DB."""
    source_db, schema = "serviceflow_test", f"sf_recovery_{uuid4().hex}"
    restore_db = f"serviceflow_restore_{uuid4().hex}"
    _safe_parent(output)
    if output.exists() or output.is_symlink():
        _fail("OUTPUT_EXISTS")
    admin = None
    source_engine = None
    restored_engine = None
    schema_created = False
    restore_created = False
    failure_code: str | None = None
    report: dict[str, Any] = {
        "passed": False,
        "rpo_target_hours": 24,
        "rto_target_minutes": 60,
        "identity_note": (
            "Keycloak identity store is not included; local demo uses synthetic realm fixture."
        ),
        "observed_checks": [],
    }
    try:
        Path(".local").mkdir(mode=0o700, exist_ok=True)
        admin = create_engine(_url(source_db))
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
        schema_created = True
        source_url = _url(source_db, schema).render_as_string(hide_password=False)
        config = Config("alembic.ini")
        config.attributes["database_url"] = source_url
        command.upgrade(config, "head")
        if database_revision(source_db, schema) != SCHEMA_REVISION:
            _fail("DRILL_SOURCE_REVISION_MISMATCH")
        report["observed_checks"].append("source_schema_revision")
        source_engine = create_engine(_url(source_db, schema))
        now = datetime.now(UTC)
        with Session(source_engine) as session:
            accounts = seed_demo(session, now)
            session.add(LlmBudget(id="s2-default", calls=2, reserved_micro_usd=777))
            principal = AuthPrincipal(
                issuer="https://local.example/realm",
                subject="recovery-fixture",
                tenant_id=accounts[0]["tenant_id"],
                customer_id=accounts[0]["customer_id"],
                role="customer",
                display_name="Recovery fixture",
            )
            session.add(principal)
            session.flush()
            session.add(
                AuthSession(
                    hash="a" * 64,
                    principal_id=principal.id,
                    csrf_token="b" * 64,
                    expires_at=now + timedelta(hours=1),
                )
            )
            session.commit()
        with tempfile.TemporaryDirectory(dir=".local") as workspace:
            work = Path(workspace).resolve()
            settings = Settings(
                database_url=source_url,
                environment="test",
                llm_mode="fake",
                synthetic_auth=True,
                oidc_enabled=False,
                write_pause_file=str(work / "write-paused"),
                _env_file=None,
            )
            with TestClient(create_app(settings, clock=lambda: now)) as client:
                headers = {"Authorization": "Bearer " + str(accounts[0]["token"])}
                asset = client.get("/api/assets", headers=headers).json()[0]
                slot = client.get("/api/slots", headers=headers).json()[0]
                booking = client.post(
                    "/api/actions",
                    headers=headers,
                    json={
                        "kind": "BOOKING_CREATE",
                        "asset_id": asset["id"],
                        "slot_id": slot["id"],
                        "idempotency_key": str(uuid4()),
                    },
                )
                if booking.status_code != 201:
                    _fail("DRILL_BOOKING_PROPOSAL_FAILED")
                booking_card = booking.json()
                booking_confirmed = client.post(
                    f"/api/actions/{booking_card['id']}/confirm",
                    headers=headers,
                    json={
                        "confirmation_id": booking_card["confirmation"]["id"],
                        "payload_hash": booking_card["payload_hash"],
                    },
                )
                if booking_confirmed.status_code != 200:
                    _fail("DRILL_BOOKING_CONFIRM_FAILED")
                proposed = client.post(
                    "/api/replacements",
                    headers=headers,
                    json={
                        "asset_id": asset["id"],
                        "part": "filter",
                        "destination": "demo-home",
                        "idempotency_key": str(uuid4()),
                    },
                )
                if proposed.status_code != 201:
                    _fail("DRILL_QUEUE_FAILED")
                card = proposed.json()
                confirmed = client.post(
                    f"/api/actions/{card['id']}/confirm",
                    headers=headers,
                    json={
                        "confirmation_id": card["confirmation"]["id"],
                        "payload_hash": card["payload_hash"],
                    },
                )
                if confirmed.status_code != 200:
                    _fail("DRILL_CONFIRM_FAILED")
            report["observed_checks"].extend(["booking_confirmed", "replacement_confirmed"])

            shipping = work / "live-shipping.sqlite3"
            port = _free_port()
            with _simulator(shipping, "after_accept_once", port):
                if not run_once(
                    source_engine, HttpShippingAdapter(f"http://127.0.0.1:{port}"), lambda: now
                ):
                    _fail("DRILL_DISPATCH_FAILED")
            report["observed_checks"].append("after_accept_loss")
            backup_dir = work / "backup"
            manifest = create_backup(
                backup_dir, shipping, database=source_db, schema=schema, quiesced=True
            )
            source_engine.dispose()
            source_engine = None
            restore_started_at = datetime.now(UTC)
            restore_report = restore_application_backup(
                backup_dir, restore_db, work / "restored-shipping.sqlite3"
            )
            restore_created = True
            report["observed_checks"].extend(
                ["manifest_validated", "pg_restore_complete", "auth_sessions_invalidated"]
            )
            snapshot_time = datetime.fromisoformat(manifest["created_at"])
            snapshot_age_seconds = max(0.0, (restore_started_at - snapshot_time).total_seconds())
            restored_engine = create_engine(_url(restore_db, schema))
            restored_shipping = work / "restored-shipping.sqlite3"
            with Session(restored_engine) as session, session.begin():
                job = session.scalar(select(OutboxJob))
                if job is None:
                    _fail("DRILL_OUTBOX_MISSING")
                job.next_attempt_at = now - timedelta(seconds=1)
                job.lease_until = None
            port = _free_port()
            with _simulator(restored_shipping, "normal", port):
                if not run_once(
                    restored_engine, HttpShippingAdapter(f"http://127.0.0.1:{port}"), lambda: now
                ):
                    _fail("DRILL_RESUME_FAILED")
            reconciliation = _restored_reconciliation(restored_engine, restored_shipping)
            with Session(restored_engine) as session:
                job = session.scalar(select(OutboxJob))
                stock = (
                    session.scalar(
                        select(Inventory).where(
                            Inventory.tenant_id == job.tenant_id,
                            Inventory.part == "filter",
                        )
                    )
                    if job is not None
                    else None
                )
                replacement = (
                    session.scalar(
                        select(ReplacementRecord).where(
                            ReplacementRecord.action_id == job.action_id
                        )
                    )
                    if job is not None
                    else None
                )
                budget = session.get(LlmBudget, "s2-default")
                active_bookings = session.scalar(
                    select(func.count()).select_from(Booking).where(Booking.status == "ACTIVE")
                )
                consumed_confirmations = session.scalar(
                    select(func.count())
                    .select_from(Confirmation)
                    .where(Confirmation.consumed_at.is_not(None))
                )
                remaining_sessions = session.scalar(select(func.count()).select_from(AuthSession))
                if (
                    job is None
                    or stock is None
                    or replacement is None
                    or budget is None
                    or job.status != "DONE"
                    or replacement.status != "SUCCEEDED"
                    or reconciliation["external_receipts"] != 1
                    or not reconciliation["final_replacements_reconciled"]
                    or reconciliation["outstanding_outbox"] != 0
                    or active_bookings != 1
                    or consumed_confirmations != 2
                    or session.get(LlmBudget, RESTORE_LOCK_ID) is None
                    or remaining_sessions != 0
                    or restore_report["invalidated_auth_sessions"] != 1
                ):
                    _fail("DRILL_RECONCILIATION_FAILED")
                if (stock.available, stock.reserved) != (9, 0) or (
                    budget.calls,
                    budget.reserved_micro_usd,
                ) != (2, 777):
                    _fail("DRILL_STATE_MISMATCH")
            _verify_public_schema_restore(work)
            report["observed_checks"].append("public_schema_restore")
            report.update(
                {
                    "passed": True,
                    "snapshot_table_counts": manifest["table_counts"],
                    "restored_table_counts": restore_report["table_counts"],
                    "external_receipts": reconciliation["external_receipts"],
                    "receipt_reconciled": reconciliation["final_replacements_reconciled"],
                    "outstanding_outbox": reconciliation["outstanding_outbox"],
                    "outbox_status": "DONE",
                    "invalidated_auth_sessions": restore_report["invalidated_auth_sessions"],
                    "active_bookings": active_bookings,
                    "consumed_confirmations": consumed_confirmations,
                    "stock": {"available": 9, "reserved": 0},
                    "budget": {"calls": 2, "reserved_micro_usd": 777},
                    "budget_review_required": restore_report["budget_review_required"],
                    "snapshot_age_seconds": round(snapshot_age_seconds, 3),
                    "restore_elapsed_seconds": restore_report["restore_elapsed_seconds"],
                    "manifest_revision": manifest["schema_revision"],
                }
            )
    except RecoveryError as exc:
        failure_code = str(exc)
    except Exception:
        failure_code = "DRILL_FAILED"
    finally:
        if restored_engine is not None:
            restored_engine.dispose()
        if source_engine is not None:
            source_engine.dispose()
        if restore_created:
            try:
                _drop_restore_database(restore_db)
            except RecoveryError:
                report["observed_checks"].append("restore_cleanup_failed")
        if schema_created and admin is not None:
            try:
                with admin.begin() as connection:
                    connection.execute(DropSchema(schema, cascade=True))
            except Exception:
                report["observed_checks"].append("schema_cleanup_failed")
        if admin is not None:
            admin.dispose()
    if failure_code is not None:
        report["error_code"] = failure_code
    _write_private_json_exclusive(output, report)
    if failure_code is not None:
        raise RecoveryError(failure_code)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Private ServiceFlow local backup and restore drill"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--output-dir", type=Path, required=True)
    backup.add_argument("--shipping-path", type=Path, required=True)
    backup.add_argument("--database", default="serviceflow")
    backup.add_argument("--schema", default="public")
    backup.add_argument("--quiesced", action="store_true")
    restore = commands.add_parser("restore")
    restore.add_argument("--backup-dir", type=Path, required=True)
    restore.add_argument("--target-database", required=True)
    restore.add_argument("--shipping-output", type=Path, required=True)
    drill = commands.add_parser("drill")
    drill.add_argument("--output", type=Path, default=Path("evidence/s6-recovery.json"))
    args = parser.parse_args()
    try:
        if args.command == "backup":
            result = create_backup(
                args.output_dir,
                args.shipping_path,
                database=args.database,
                schema=args.schema,
                quiesced=args.quiesced,
            )
        elif args.command == "drill":
            result = run_drill(args.output)
        else:
            result = restore_application_backup(
                args.backup_dir, args.target_database, args.shipping_output
            )
        print(json.dumps({"ok": True, "result": result}, sort_keys=True))
    except RecoveryError as exc:
        print(json.dumps({"ok": False, "code": str(exc)}))
        raise SystemExit(2) from None
    except Exception:
        print(json.dumps({"ok": False, "code": "RECOVERY_FAILED"}))
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
