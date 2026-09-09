"""One explicitly paid Luna replacement tool call; synthetic shipping, shared durable budget."""

import argparse
import json
import os
import socket
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema
from verify_s3_recovery import simulator

from serviceflow.adapters.budget import budget_status
from serviceflow.adapters.llm import OpenAIAdapter
from serviceflow.adapters.shipping import HttpShippingAdapter
from serviceflow.api.main import create_app
from serviceflow.db.models import LlmCall
from serviceflow.db.seed import seed_demo
from serviceflow.db.session import build_engine
from serviceflow.settings import Settings
from serviceflow.worker.jobs import run_once


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    settings = Settings(llm_mode="openai")
    url = make_url(settings.database_url.get_secret_value())
    if settings.environment != "development" or url.host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("Requires local synthetic development database")
    budget_engine = build_engine(settings)
    before = budget_status(budget_engine, settings)
    if before["max_calls"] is not None and before["calls"] >= before["max_calls"]:
        raise SystemExit("Call cap reached; no reset performed")
    base = url.set(database="serviceflow_test")
    admin = create_engine(base)
    schema = f"sf_s3_live_{uuid4().hex}"
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    scoped = base.update_query_dict({"options": f"-csearch_path={schema}"})
    database_url = scoped.render_as_string(hide_password=False)
    engine = create_engine(scoped)
    report = {"passed": False, "before": before, "call": None}
    call_id = None
    try:
        config = Config("alembic.ini")
        config.attributes["database_url"] = database_url
        command.upgrade(config, "head")
        with Session(engine) as session:
            accounts = seed_demo(session, datetime.now(UTC))
            session.commit()
        app = create_app(Settings(database_url=database_url, _env_file=None))
        with TestClient(app) as client, tempfile.TemporaryDirectory(dir=".local") as temp:
            app.state.llm = OpenAIAdapter(settings, budget_engine)
            headers = {"Authorization": "Bearer " + str(accounts[0]["token"])}
            cid = client.post("/api/conversations", headers=headers, json={}).json()["id"]
            response = client.post(
                f"/api/conversations/{cid}/messages",
                headers=headers,
                json={
                    "message": (
                        "내 제품의 filter 부품을 합성 배송지 demo-home으로 교체 접수 제안해 주세요."
                    ),
                    "idempotency_key": str(uuid4()),
                },
            )
            assert response.status_code == 200
            view = response.json()
            call_id = UUID(view["turns"][-1]["id"])
            card = view["pending_action"]
            assert card and card["kind"] == "PART_REPLACEMENT"
            assert client.get("/api/replacements", headers=headers).json() == []
            queued = client.post(
                f"/api/actions/{card['id']}/confirm",
                headers=headers,
                json={
                    "confirmation_id": card["confirmation"]["id"],
                    "payload_hash": card["payload_hash"],
                },
            )
            assert queued.status_code == 200 and queued.json()["status"] == "QUEUED"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            env = {
                **os.environ,
                "SERVICEFLOW_SHIPPING_FAULT": "normal",
                "SERVICEFLOW_SHIPPING_STATE_PATH": str(Path(temp).resolve() / "shipping.db"),
            }
            with simulator(env, port):
                assert run_once(
                    engine,
                    HttpShippingAdapter(f"http://127.0.0.1:{port}"),
                    lambda: datetime.now(UTC),
                )
            final = client.get(f"/api/actions/{card['id']}", headers=headers).json()
            assert final["status"] == "SUCCEEDED" and final["result"]["external_id"]
            report.update(
                {
                    "passed": True,
                    "tool_kind": card["kind"],
                    "after_confirm": "QUEUED",
                    "after_worker": final["status"],
                    "shipping": "local simulator only",
                }
            )
    finally:
        with Session(budget_engine) as session:
            call = session.get(LlmCall, call_id) if call_id else None
            if call:
                report["call"] = {
                    key: getattr(call, key)
                    for key in (
                        "model",
                        "reasoning",
                        "status",
                        "input_tokens",
                        "output_tokens",
                        "reasoning_tokens",
                        "actual_micro_usd",
                        "duration_ms",
                        "error_code",
                    )
                }
        report["after"] = budget_status(budget_engine, settings)
        Path("evidence/s3-live.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()
        budget_engine.dispose()


if __name__ == "__main__":
    main()
