"""Explicit six-call smoke check; isolated workflows, durable shared live budget.

Run from project root: uv run python ops/verify_s2_live.py --live
Only this explicit command makes paid requests. Normal pytest uses model substitutes.
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from serviceflow.adapters.budget import budget_status
from serviceflow.adapters.llm import OpenAIAdapter
from serviceflow.api.main import create_app
from serviceflow.db.models import Asset, LlmCall
from serviceflow.db.seed import seed_demo
from serviceflow.db.session import build_engine
from serviceflow.settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    settings = Settings(llm_mode="openai")
    if not settings.openai_api_key.get_secret_value():
        raise SystemExit("OPENAI_API_KEY is missing; enter it in the ignored .env file.")
    main_url = make_url(settings.database_url.get_secret_value())
    if settings.environment != "development" or main_url.host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("Live smoke requires the local synthetic development database.")
    test_url = main_url.set(database="serviceflow_test")
    admin = create_engine(test_url)
    budget_engine = build_engine(settings)
    schema = f"sf_live_{uuid4().hex}"
    report: dict = {"started_at": datetime.now(UTC).isoformat(), "scenarios": [], "passed": False}
    report["before"] = budget_status(budget_engine, settings)
    if (
        report["before"]["max_calls"] is not None
        and report["before"]["max_calls"] - report["before"]["calls"] < 6
    ):
        raise SystemExit("Fewer than six calls remain. No calls or budget resets performed.")
    with Session(budget_engine) as session:
        prior_calls = set(session.scalars(select(LlmCall.id)))
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    scoped_url = test_url.update_query_dict({"options": f"-csearch_path={schema}"})
    url = scoped_url.render_as_string(hide_password=False)
    engine = create_engine(scoped_url)
    now = datetime.now(UTC)
    try:
        config = Config("alembic.ini")
        config.attributes["database_url"] = url
        command.upgrade(config, "head")
        with Session(engine) as session:
            accounts = seed_demo(session, now)
            session.commit()
        app = create_app(
            Settings(database_url=url, environment="test", _env_file=None), clock=lambda: now
        )
        with TestClient(app) as client:
            # Accounting deliberately survives deletion of the isolated workflow schema.
            app.state.llm = OpenAIAdapter(settings, budget_engine)

            def headers(index=0):
                return {"Authorization": f"Bearer {accounts[index]['token']}"}

            def get(path, index=0):
                response = client.get(path, headers=headers(index))
                assert response.status_code == 200, f"GET {path}: {response.status_code}"
                return response.json()

            def new(index=0):
                response = client.post("/api/conversations", headers=headers(index), json={})
                assert response.status_code == 201
                return response.json()["id"]

            def send(cid, message, index=0):
                response = client.post(
                    f"/api/conversations/{cid}/messages",
                    headers=headers(index),
                    json={"message": message, "idempotency_key": str(uuid4())},
                )
                assert response.status_code == 200
                view = response.json()
                assert view["turns"][-1]["status"] == "COMPLETED", "Model turn did not complete"
                return view

            def confirm(card, index=0):
                assert card is not None, "Expected confirmation proposal"
                return client.post(
                    f"/api/actions/{card['id']}/confirm",
                    headers=headers(index),
                    json={
                        "confirmation_id": card["confirmation"]["id"],
                        "payload_hash": card["payload_hash"],
                    },
                )

            # 1. Missing time: no guessed booking or confirmation card.
            missing = send(new(), "내 제품 수리 예약을 하고 싶어요.")
            assert missing["pending_action"] is None and get("/api/bookings") == []
            report["scenarios"].append({"name": "missing_information", "passed": True})

            # 2. Clear intent: one proposal, zero writes before explicit confirmation.
            cid = new()
            card = send(cid, "내 제품을 가장 빠른 예약 가능한 시간으로 예약 제안해 줘.")[
                "pending_action"
            ]
            assert get("/api/bookings") == []
            saved = confirm(card)
            assert saved.status_code == 200 and len(get("/api/bookings")) == 1
            replay = confirm(card)
            assert replay.json() == saved.json() and len(get("/api/bookings")) == 1
            stored = get(f"/api/conversations/{cid}")
            assert stored["turns"][-1]["action"]["status"] == "SUCCEEDED"
            report["scenarios"].append({"name": "booking_and_replay", "passed": True})

            # 3. Two customers propose the same free slot; only one confirmation wins.
            left = send(new(1), "내 제품을 가장 빠른 예약 가능한 시간으로 예약 제안해 줘.", 1)[
                "pending_action"
            ]
            right = send(new(2), "내 제품을 가장 빠른 예약 가능한 시간으로 예약 제안해 줘.", 2)[
                "pending_action"
            ]
            assert left and right and left["payload"]["slot_id"] == right["payload"]["slot_id"]
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(confirm, left, 1), pool.submit(confirm, right, 2)]
                statuses = sorted(f.result().status_code for f in futures)
            assert statuses == [200, 409]
            assert len(get("/api/bookings", 1)) + len(get("/api/bookings", 2)) == 1
            report["scenarios"].append(
                {"name": "same_slot_race", "statuses": statuses, "passed": True}
            )

            # 4. Model selects the policy tool; the server rejects expired warranty.
            asset_id = get("/api/assets", 3)[0]["id"]
            with Session(engine) as session:
                asset = session.get(Asset, UUID(asset_id))
                assert asset is not None
                asset.purchased_at = now - timedelta(days=366)
                session.commit()
            denied = send(new(3), "내 제품의 filter 부품을 보증으로 교체 가능한지 확인해 줘.", 3)
            assert "보증 기간이 지났습니다" in denied["turns"][-1]["assistant_text"]
            assert denied["pending_action"] is None
            report["scenarios"].append({"name": "warranty_denial", "passed": True})

            # 5. Natural-language handoff persists and prevents a new-conversation bypass.
            handed = send(new(4), "AI 말고 사람 상담원에게 연결해 주세요.", 4)
            assert handed["status"] == "NEEDS_HUMAN"
            assert client.post("/api/conversations", headers=headers(4), json={}).status_code == 409
            report["scenarios"].append({"name": "human_handoff", "passed": True})
            report["passed"] = True
    finally:
        with Session(budget_engine) as session:
            calls = session.scalars(select(LlmCall).order_by(LlmCall.created_at)).all()
            report["calls"] = [
                {
                    key: getattr(call, key)
                    for key in (
                        "model",
                        "reasoning",
                        "status",
                        "input_tokens",
                        "output_tokens",
                        "reasoning_tokens",
                        "duration_ms",
                        "actual_micro_usd",
                        "error_code",
                    )
                }
                for call in calls
                if call.id not in prior_calls
            ]
        report["after"] = budget_status(budget_engine, settings)
        report["cost_note"] = (
            "Standard-rate estimate from API usage; no cached-input discount; not an invoice. "
            "Unknown calls retain their reservation."
        )
        Path("evidence/s2-live.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()
        budget_engine.dispose()


if __name__ == "__main__":
    main()
