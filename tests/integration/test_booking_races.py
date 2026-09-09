from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.integration


def test_twenty_simultaneous_confirmations_have_one_slot_winner(
    booking_env, propose_booking, confirm_booking
):
    # Exercise the DB race with all 20 requests admitted; S6 capacity is tested separately.
    booking_env.app.state.settings.request_max_inflight = 32
    tenant = booking_env.accounts[0]["tenant_id"]
    customers = [i for i, a in enumerate(booking_env.accounts) if a["tenant_id"] == tenant]
    assert len(customers) == 20
    slot_id = booking_env.slots()[0]["id"]
    proposals = []
    for customer in customers:
        response = propose_booking(customer=customer, slot_id=slot_id)
        assert response.status_code == 201, response.text
        proposals.append((customer, response.json()))
    barrier = Barrier(20)

    def run(item):
        customer, card = item
        barrier.wait(timeout=15)
        return confirm_booking(card, customer=customer).status_code

    with ThreadPoolExecutor(max_workers=20) as pool:
        statuses = list(pool.map(run, proposals))
    assert statuses.count(200) == 1, statuses
    assert statuses.count(409) == 19, statuses
    with booking_env.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM bookings WHERE status='ACTIVE' AND slot_id=:slot"),
                {"slot": slot_id},
            ).scalar_one()
            == 1
        )
        assert (
            conn.execute(text("SELECT count(*) FROM actions WHERE status='SUCCEEDED'")).scalar_one()
            == 1
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM confirmations WHERE consumed_at IS NOT NULL")
            ).scalar_one()
            == 1
        )


def test_twenty_replays_of_one_confirmation_have_one_effect(
    booking_env, propose_booking, confirm_booking
):
    booking_env.app.state.settings.request_max_inflight = 32
    card = propose_booking().json()
    barrier = Barrier(20)

    def run(_):
        barrier.wait(timeout=15)
        response = confirm_booking(card)
        return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(run, range(20)))
    assert all(status == 200 for status, _ in results), results
    assert all(body == results[0][1] for _, body in results)
    assert len(booking_env.bookings()) == 1
    with booking_env.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM bookings")).scalar_one() == 1


def test_concurrent_same_key_proposals_return_one_action(booking_env, propose_booking):
    slot = booking_env.slots()[0]["id"]
    asset = booking_env.assets()[0]["id"]
    barrier = Barrier(8)

    def run(_):
        barrier.wait(timeout=15)
        return propose_booking(key="parallel-same-key", slot_id=slot, asset_id=asset)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, range(8)))
    assert all(r.status_code == 201 for r in results), [r.text for r in results]
    assert len({r.json()["id"] for r in results}) == 1
    with booking_env.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM actions")).scalar_one() == 1
