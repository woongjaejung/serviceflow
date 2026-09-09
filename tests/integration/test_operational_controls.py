from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from serviceflow.adapters.llm import FakeAdapter
from serviceflow.adapters.shipping import ShippingResult
from serviceflow.db.models import Action
from serviceflow.worker.jobs import run_once

pytestmark = pytest.mark.integration


def test_pause_blocks_new_writes_and_worker_but_keeps_reads(
    booking_env, queue_replacement, tmp_path
):
    env = booking_env
    card = queue_replacement()
    pause = tmp_path / "pause"
    env.app.state.settings.write_pause_file = str(pause)
    pause.touch()
    assert env.client.get("/api/assets", headers=env.headers()).status_code == 200
    response = env.client.post("/api/conversations", headers=env.headers(), json={})
    assert response.status_code == 503 and response.json()["detail"]["code"] == "WRITE_PAUSED"
    assert response.headers["cache-control"] == "no-store"

    class NeverShip:
        def lookup(self, request):
            raise AssertionError("must not claim")

        def submit(self, request):
            return ShippingResult("UNKNOWN")

    assert run_once(env.engine, NeverShip(), lambda: env.now[0], pause_file=pause) is False
    with Session(env.engine) as session:
        assert session.get(Action, UUID(card["id"])).status == "QUEUED"
    pause.unlink()
    assert env.client.post("/api/conversations", headers=env.headers(), json={}).status_code == 201


def test_rate_limit_uses_authenticated_account_and_body_limit(booking_env):
    env = booking_env
    env.app.state.settings.request_rate_per_minute = 2
    for _ in range(2):
        assert env.client.get("/api/assets", headers=env.headers()).status_code == 200
    response = env.client.get("/api/assets", headers=env.headers())
    assert response.status_code == 429 and response.headers["retry-after"] == "60"
    assert env.client.get("/api/assets", headers=env.headers(1)).status_code == 200
    assert (
        env.client.post(
            "/api/conversations", headers=env.headers(1), content=b"x" * 32769
        ).status_code
        == 413
    )


def test_model_capacity_does_not_leave_processing_turn_or_call_model(booking_env):
    env = booking_env
    env.app.state.settings.model_max_inflight = 1
    entered, release = Event(), Event()

    class Blocking(FakeAdapter):
        def decide(self, *args):
            entered.set()
            assert release.wait(timeout=10)
            return super().decide(*args)

    env.app.state.llm = Blocking()
    first = env.client.post("/api/conversations", headers=env.headers(), json={}).json()["id"]
    second = env.client.post("/api/conversations", headers=env.headers(1), json={}).json()["id"]

    def message(cid, index):
        return env.client.post(
            f"/api/conversations/{cid}/messages",
            headers=env.headers(index),
            json={"message": "예약하고 싶어요", "idempotency_key": "capacity"},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(message, first, 0)
        try:
            assert entered.wait(timeout=10)
            response = message(second, 1)
            assert (
                response.status_code == 429
                and response.json()["detail"]["code"] == "MODEL_CAPACITY_LIMIT"
            )
            view = env.client.get(f"/api/conversations/{second}", headers=env.headers(1)).json()
            assert view["turns"][-1]["status"] == "FAILED"
        finally:
            release.set()
        assert running.result(timeout=10).status_code == 200
    assert env.app.state.controls.counts["model"] == 0


def test_request_capacity_rejects_before_handler_and_releases(booking_env):
    env = booking_env
    env.app.state.settings.request_max_inflight = 1
    entered, release = Event(), Event()

    @env.app.get("/api/capacity-test")
    def block():
        entered.set()
        assert release.wait(timeout=10)
        return {"ok": True}

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(env.client.get, "/api/capacity-test")
        try:
            assert entered.wait(timeout=10)
            response = env.client.get("/api/assets", headers=env.headers())
            assert response.status_code == 429
            assert response.json()["detail"]["code"] == "CAPACITY_LIMIT"
        finally:
            release.set()
        assert running.result(timeout=10).status_code == 200
    assert env.app.state.controls.counts["request"] == 0
    assert env.client.get("/api/assets", headers=env.headers()).status_code == 200
