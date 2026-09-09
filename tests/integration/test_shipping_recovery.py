import sqlite3
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.adapters.shipping import HttpShippingAdapter, ShippingResult
from serviceflow.db.models import Inventory, OutboxJob
from serviceflow.simulators.shipping import create_app
from serviceflow.worker import jobs


def adapter_for(client):
    def handle(request):
        response = client.request(
            request.method,
            str(request.url),
            content=request.content,
            headers={"content-type": "application/json"},
        )
        return httpx.Response(response.status_code, content=response.content)

    return HttpShippingAdapter(transport=httpx.MockTransport(handle))


@pytest.mark.parametrize("mode", ["before_accept_once", "after_accept_once"])
def test_response_loss_recovers_one_external_receipt_after_simulator_restart(
    booking_env, queue_replacement, tmp_path, mode
):
    env = booking_env
    card = queue_replacement()
    path = tmp_path / "shipping.db"
    with TestClient(create_app(path=path, mode=mode)) as client:
        assert jobs.run_once(env.engine, adapter_for(client), lambda: env.now[0])
    view = env.client.get(f"/api/actions/{card['id']}", headers=env.headers()).json()
    assert view["status"] == "UNKNOWN_EXTERNAL_RESULT"
    with Session(env.engine) as session:
        stock = session.get(Inventory, (env.accounts[0]["tenant_id"], "filter"))
        assert (stock.available, stock.reserved) == (9, 1)
    env.now[0] += timedelta(seconds=3)
    with TestClient(create_app(path=path)) as client:
        assert jobs.run_once(env.engine, adapter_for(client), lambda: env.now[0])
    view = env.client.get(f"/api/actions/{card['id']}", headers=env.headers()).json()
    assert view["status"] == "SUCCEEDED" and view["result"]["external_id"]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 1
    with Session(env.engine) as session:
        stock = session.get(Inventory, (env.accounts[0]["tenant_id"], "filter"))
        assert (stock.available, stock.reserved) == (9, 0)


def test_persistent_unknown_exhausts_without_refund_or_new_duplicate(
    booking_env, queue_replacement
):
    env = booking_env
    card = queue_replacement()

    class Unavailable:
        calls = 0

        def lookup(self, request):
            self.calls += 1
            return ShippingResult("UNKNOWN")

        def submit(self, request):
            raise AssertionError("Unknown lookup cannot authorize resubmit")

    adapter = Unavailable()
    for _ in range(6):
        assert jobs.run_once(env.engine, adapter, lambda: env.now[0])
        env.now[0] += timedelta(seconds=33)
    assert not jobs.run_once(env.engine, adapter, lambda: env.now[0])
    assert adapter.calls == 6
    view = env.client.get(f"/api/actions/{card['id']}", headers=env.headers()).json()
    assert view["status"] == "NEEDS_HUMAN"
    with Session(env.engine) as session:
        stock = session.get(Inventory, (env.accounts[0]["tenant_id"], "filter"))
        assert (stock.available, stock.reserved) == (9, 1)
        assert session.scalar(select(OutboxJob)).status == "NEEDS_HUMAN"
    response = env.client.post(
        "/api/replacements",
        headers=env.headers(),
        json={
            "asset_id": env.assets()[0]["id"],
            "part": "filter",
            "destination": "demo-home",
            "idempotency_key": "another",
        },
    )
    assert response.status_code == 409
