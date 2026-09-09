from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.adapters.shipping import ShippingResult
from serviceflow.db.models import Action, OutboxJob
from serviceflow.worker import jobs


def test_crashed_worker_and_late_response_cannot_overwrite_new_owner(
    booking_env, queue_replacement
):
    env = booking_env
    queue_replacement()
    old = jobs.claim(env.engine, lambda: env.now[0])
    assert old
    env.now[0] += timedelta(seconds=31)
    current = jobs.claim(env.engine, lambda: env.now[0])
    assert current
    assert old.token != current.token and old.request == current.request
    assert not jobs.finish(env.engine, old, ShippingResult("REJECTED"), lambda: env.now[0])
    assert jobs.finish(
        env.engine,
        current,
        ShippingResult("ACCEPTED", external_id="sim-confirmed"),
        lambda: env.now[0],
    )
    assert not jobs.finish(env.engine, old, ShippingResult("REJECTED"), lambda: env.now[0])


def test_finish_checks_clock_after_lock_wait_and_exact_expiry(
    booking_env, queue_replacement, monkeypatch
):
    env = booking_env
    queue_replacement()
    claimed = jobs.claim(env.engine, lambda: env.now[0])
    assert claimed
    original = jobs._lock_tenant

    def delayed(session, tenant_id):
        original(session, tenant_id)
        env.now[0] += timedelta(seconds=30)

    monkeypatch.setattr(jobs, "_lock_tenant", delayed)
    assert not jobs.finish(
        env.engine, claimed, ShippingResult("ACCEPTED", external_id="late"), lambda: env.now[0]
    )
    with Session(env.engine) as session:
        assert session.scalar(select(Action)).status != "SUCCEEDED"


def test_repeated_claim_crashes_are_bounded_without_seventh_external_attempt(
    booking_env, queue_replacement
):
    env = booking_env
    queue_replacement()
    for _ in range(6):
        assert jobs.claim(env.engine, lambda: env.now[0])
        env.now[0] += timedelta(seconds=31)
    assert jobs.claim(env.engine, lambda: env.now[0]) is None
    with Session(env.engine) as session:
        assert session.scalar(select(OutboxJob)).status == "NEEDS_HUMAN"
        assert session.scalar(select(Action)).status == "NEEDS_HUMAN"
