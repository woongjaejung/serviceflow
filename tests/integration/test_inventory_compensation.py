from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from serviceflow.adapters.shipping import ShippingResult
from serviceflow.db.models import Inventory, OutboxJob, ReplacementRecord
from serviceflow.worker import jobs


def test_definitive_rejection_refunds_exactly_once(booking_env, queue_replacement, confirm_booking):
    env = booking_env
    card = queue_replacement()
    claimed = jobs.claim(env.engine, lambda: env.now[0])
    assert claimed is not None
    assert jobs.finish(env.engine, claimed, ShippingResult("REJECTED"), lambda: env.now[0])
    assert not jobs.finish(env.engine, claimed, ShippingResult("REJECTED"), lambda: env.now[0])
    assert confirm_booking(card).json()["status"] == "FAILED"
    with Session(env.engine) as session:
        stock = session.get(Inventory, (env.accounts[0]["tenant_id"], "filter"))
        assert (stock.available, stock.reserved) == (10, 0)


def test_twenty_approvals_cannot_oversell_last_item(booking_env, confirm_booking):
    env = booking_env
    # Exercise the database race; admission control has separate capacity tests.
    env.app.state.settings.request_max_inflight = 32
    with Session(env.engine) as session:
        stock = session.get(Inventory, (env.accounts[0]["tenant_id"], "filter"))
        stock.available = 1
        session.commit()
    cards = []
    for index in range(20):
        response = env.client.post(
            "/api/replacements",
            headers=env.headers(index),
            json={
                "asset_id": env.assets(index)[0]["id"],
                "part": "filter",
                "destination": "demo-home",
                "idempotency_key": str(uuid4()),
            },
        )
        assert response.status_code == 201, response.text
        cards.append(response.json())
    with ThreadPoolExecutor(max_workers=20) as pool:
        statuses = list(
            pool.map(
                lambda pair: confirm_booking(pair[1], customer=pair[0]).status_code,
                enumerate(cards),
            )
        )
    assert statuses.count(200) == 1 and statuses.count(409) == 19
    with Session(env.engine) as session:
        stock = session.get(Inventory, (env.accounts[0]["tenant_id"], "filter"))
        assert (stock.available, stock.reserved) == (0, 1)
        assert session.scalar(select(func.count()).select_from(OutboxJob)) == 1
        assert session.scalar(select(func.count()).select_from(ReplacementRecord)) == 1
