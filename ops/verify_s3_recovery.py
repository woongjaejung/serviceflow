"""Run real simulator and worker subprocesses against an isolated synthetic DB schema."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from serviceflow.api.main import create_app
from serviceflow.db.models import Inventory, OutboxJob
from serviceflow.db.seed import seed_demo
from serviceflow.settings import Settings


@contextmanager
def simulator(env, port):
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
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        with httpx.Client(trust_env=False, timeout=1) as client:
            for _ in range(80):
                try:
                    if client.get(f"http://127.0.0.1:{port}/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("Simulator did not start")
        yield
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main():
    base = make_url(
        "postgresql+psycopg://serviceflow:serviceflow_local_only@127.0.0.1:55432/serviceflow_test"
    )
    admin = create_engine(base)
    schema = f"sf_s3_process_{uuid4().hex}"
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    scoped = base.update_query_dict({"options": f"-csearch_path={schema}"})
    url = scoped.render_as_string(hide_password=False)
    engine = create_engine(scoped)
    report = {"passed": False, "mode": "synthetic shipping, no model calls", "cases": []}
    try:
        config = Config("alembic.ini")
        config.attributes["database_url"] = url
        command.upgrade(config, "head")
        with Session(engine) as session:
            accounts = seed_demo(session, datetime.now(UTC))
            session.commit()
        Path(".local").mkdir(exist_ok=True)
        with (
            tempfile.TemporaryDirectory(dir=".local") as temp,
            TestClient(create_app(Settings(database_url=url, _env_file=None))) as client,
        ):
            for index, scenario in enumerate(
                ("lost_response_restart", "accepted_then_worker_crash")
            ):
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                state = Path(temp).resolve() / f"{scenario}.sqlite3"
                env = {
                    **os.environ,
                    "SERVICEFLOW_DATABASE_URL": url,
                    "SERVICEFLOW_LLM_MODE": "fake",
                    "SERVICEFLOW_SHIPPING_BASE_URL": f"http://127.0.0.1:{port}",
                    "SERVICEFLOW_SHIPPING_STATE_PATH": str(state),
                    "SERVICEFLOW_SHIPPING_FAULT": "after_accept_once" if index == 0 else "normal",
                }
                headers = {"Authorization": "Bearer " + str(accounts[index]["token"])}
                asset = client.get("/api/assets", headers=headers).json()[0]
                card = client.post(
                    "/api/replacements",
                    headers=headers,
                    json={
                        "asset_id": asset["id"],
                        "part": "filter",
                        "destination": "demo-home",
                        "idempotency_key": str(uuid4()),
                    },
                ).json()
                queued = client.post(
                    f"/api/actions/{card['id']}/confirm",
                    headers=headers,
                    json={
                        "confirmation_id": card["confirmation"]["id"],
                        "payload_hash": card["payload_hash"],
                    },
                )
                assert queued.status_code == 200 and queued.json()["status"] == "QUEUED"

                def worker(worker_env=env):
                    result = subprocess.run(
                        [sys.executable, "-m", "serviceflow.worker.jobs", "--once"],
                        env=worker_env,
                        capture_output=True,
                        timeout=15,
                    )
                    assert result.returncode == 0, "Worker returned nonzero"

                with simulator(env, port):
                    if index == 0:
                        worker()
                    else:
                        code = (
                            "import os; from datetime import UTC,datetime; "
                            "from serviceflow.worker.jobs import claim; "
                            "from serviceflow.db.session import build_engine; "
                            "from serviceflow.settings import Settings; "
                            "from serviceflow.adapters.shipping import HttpShippingAdapter; "
                            "s=Settings(); e=build_engine(s); c=claim(e,lambda:datetime.now(UTC)); "
                            "r=HttpShippingAdapter(s.shipping_base_url).submit(c.request); "
                            'assert r.status=="ACCEPTED"; os._exit(17)'
                        )
                        crashed = subprocess.run(
                            [sys.executable, "-c", code], env=env, capture_output=True, timeout=15
                        )
                        assert crashed.returncode == 17
                before = client.get(f"/api/actions/{card['id']}", headers=headers).json()["status"]
                assert before == ("UNKNOWN_EXTERNAL_RESULT" if index == 0 else "EXECUTING")
                with Session(engine) as session:
                    job = session.scalar(select(OutboxJob).where(OutboxJob.action_id == card["id"]))
                    # Accelerate this test's lease/retry only; keep production durations.
                    job.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
                    if job.lease_until:
                        job.lease_until = datetime.now(UTC) - timedelta(seconds=1)
                    session.commit()
                env["SERVICEFLOW_SHIPPING_FAULT"] = "normal"
                with simulator(env, port):
                    worker()
                final = client.get(f"/api/actions/{card['id']}", headers=headers).json()
                assert final["status"] == "SUCCEEDED" and final["result"]["external_id"]
                with sqlite3.connect(state) as db:
                    receipts = db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
                assert receipts == 1
                with Session(engine) as session:
                    stock = session.get(Inventory, (accounts[index]["tenant_id"], "filter"))
                    assert stock.reserved == 0
                    assert stock.available == 9 - index
                report["cases"].append(
                    {
                        "name": scenario,
                        "before": before,
                        "after": final["status"],
                        "receipts": receipts,
                        "passed": True,
                    }
                )
            report["passed"] = True
    finally:
        Path("evidence/s3-process-recovery.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


if __name__ == "__main__":
    main()
