import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.integration


def test_proposal_does_not_book_until_confirmation_and_replay_has_one_effect(
    booking_env, propose_booking, confirm_booking
):
    response = propose_booking()
    assert response.status_code == 201, response.text
    card = response.json()
    assert card["status"] == "NEEDS_CONFIRMATION"
    assert card["result"] is None
    assert booking_env.bookings() == []
    confirmed = confirm_booking(card)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "SUCCEEDED"
    assert confirmed.json()["confirmation"]["consumed_at"] is not None
    replay = confirm_booking(card)
    assert replay.status_code == 200
    assert replay.json() == confirmed.json()
    booking_env.now[0] += timedelta(days=2)
    assert confirm_booking(card).json() == confirmed.json()
    assert len(booking_env.bookings()) == 1
    with booking_env.engine.connect() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM bookings WHERE status='ACTIVE'")).scalar_one()
            == 1
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM confirmations WHERE consumed_at IS NOT NULL")
            ).scalar_one()
            == 1
        )


def test_same_key_same_request_reuses_action_and_different_payload_conflicts(
    booking_env, propose_booking
):
    slots = booking_env.slots()
    first = propose_booking(key="same-key", slot_id=slots[0]["id"])
    assert first.status_code == 201, first.text
    assert propose_booking(key="same-key", slot_id=slots[0]["id"]).json() == first.json()
    assert propose_booking(key="same-key", slot_id=slots[1]["id"]).status_code == 409
    assert propose_booking(key="same-key", customer=1, slot_id=slots[0]["id"]).status_code == 409


def test_new_key_does_not_bypass_active_asset_rule(booking_env, propose_booking, confirm_booking):
    slots = booking_env.slots()
    first = propose_booking(slot_id=slots[0]["id"]).json()
    second = propose_booking(slot_id=slots[1]["id"]).json()
    assert confirm_booking(first).status_code == 200
    assert confirm_booking(second).status_code == 409
    assert propose_booking(slot_id=slots[1]["id"]).status_code == 409
    assert len(booking_env.bookings()) == 1


@pytest.mark.parametrize("seconds,expected", [(599.999, 200), (600, 410), (601, 410)])
def test_confirmation_expiry_boundary(
    seconds, expected, booking_env, propose_booking, confirm_booking
):
    card = propose_booking().json()
    booking_env.now[0] += timedelta(seconds=seconds)
    response = confirm_booking(card)
    assert response.status_code == expected, response.text
    assert len(booking_env.bookings()) == (1 if expected == 200 else 0)


def test_configurable_confirmation_lifetime(booking_env, propose_booking, confirm_booking):
    booking_env.app.state.settings.confirmation_ttl_seconds = 30
    card = propose_booking().json()
    booking_env.now[0] += timedelta(seconds=30)
    assert confirm_booking(card).status_code == 410


def test_confirmation_swap_and_hash_tamper_are_rejected(
    booking_env, propose_booking, confirm_booking
):
    first = propose_booking().json()
    second = propose_booking().json()
    assert confirm_booking(first, confirmation_id=second["confirmation"]["id"]).status_code == 409
    assert confirm_booking(first, payload_hash="0" * 64).status_code == 409
    assert booking_env.bookings() == []
    assert confirm_booking(first).status_code == 200
    assert confirm_booking(first, payload_hash="0" * 64).status_code == 409


@pytest.mark.parametrize(
    "mutation", ["asset", "slot", "slot_time", "policy", "payload", "confirmation_hash"]
)
def test_current_card_versions_and_stored_payload_rechecked(
    mutation, booking_env, propose_booking, confirm_booking
):
    asset = booking_env.assets()[0]
    slot = booking_env.slots()[0]
    card = propose_booking(asset_id=asset["id"], slot_id=slot["id"]).json()
    with booking_env.engine.begin() as conn:
        if mutation == "asset":
            conn.execute(
                text("UPDATE assets SET version=version+1 WHERE id=:id"), {"id": asset["id"]}
            )
        elif mutation == "slot":
            conn.execute(
                text("UPDATE slots SET version=version+1 WHERE id=:id"), {"id": slot["id"]}
            )
        elif mutation == "slot_time":
            conn.execute(
                text("UPDATE slots SET starts_at=starts_at + interval '1 hour' WHERE id=:id"),
                {"id": slot["id"]},
            )
        elif mutation == "policy":
            conn.execute(
                text("UPDATE actions SET policy_version='changed-policy' WHERE id=:id"),
                {"id": card["id"]},
            )
        elif mutation == "payload":
            changed = {**card["payload"], "slot_id": str(uuid4())}
            conn.execute(
                text("UPDATE actions SET payload=CAST(:payload AS JSON) WHERE id=:id"),
                {"id": card["id"], "payload": json.dumps(changed)},
            )
        else:
            conn.execute(
                text("UPDATE confirmations SET payload_hash=:hash WHERE action_id=:id"),
                {"id": card["id"], "hash": "0" * 64},
            )
    rejected = confirm_booking(card)
    assert rejected.status_code == 409, rejected.text
    assert booking_env.bookings() == []


def test_change_conflict_preserves_old_booking_and_cancel_releases_slot(
    booking_env, propose_booking, confirm_booking
):
    slots = booking_env.slots()
    create = propose_booking(slot_id=slots[0]["id"]).json()
    created = confirm_booking(create).json()
    booking_id = created["result"]["booking_id"]
    before = booking_env.bookings()[0]
    pending = propose_booking(
        kind="BOOKING_CHANGE", booking_id=booking_id, slot_id=slots[1]["id"]
    ).json()
    other = propose_booking(customer=1, slot_id=slots[1]["id"]).json()
    assert confirm_booking(other, customer=1).status_code == 200
    assert confirm_booking(pending).status_code == 409
    assert booking_env.bookings()[0] == before
    change = propose_booking(
        kind="BOOKING_CHANGE", booking_id=booking_id, slot_id=slots[2]["id"]
    ).json()
    changed = confirm_booking(change)
    assert changed.status_code == 200, changed.text
    assert changed.json()["result"]["slot_id"] == slots[2]["id"]
    assert changed.json()["result"]["version"] == before["version"] + 1
    assert confirm_booking(create).json() == created
    cancel = propose_booking(kind="BOOKING_CANCEL", booking_id=booking_id).json()
    cancelled = confirm_booking(cancel)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["result"]["status"] == "CANCELLED"
    assert confirm_booking(cancel).json() == cancelled.json()
    assert slots[2]["id"] in [slot["id"] for slot in booking_env.slots()]
    replacement = propose_booking(slot_id=slots[2]["id"]).json()
    assert confirm_booking(replacement).status_code == 200


def test_stale_change_card_cannot_overwrite_new_booking_version(
    booking_env, propose_booking, confirm_booking
):
    slots = booking_env.slots()
    create = propose_booking(slot_id=slots[0]["id"]).json()
    booking_id = confirm_booking(create).json()["result"]["booking_id"]
    first = propose_booking(
        kind="BOOKING_CHANGE", booking_id=booking_id, slot_id=slots[1]["id"]
    ).json()
    stale = propose_booking(
        kind="BOOKING_CHANGE", booking_id=booking_id, slot_id=slots[2]["id"]
    ).json()
    assert confirm_booking(first).status_code == 200
    assert confirm_booking(stale).status_code == 409
    assert booking_env.bookings()[0]["slot_id"] == slots[1]["id"]


def test_confirmation_clock_is_checked_after_waiting_for_tenant_lock(
    booking_env, propose_booking, confirm_booking, monkeypatch
):
    from datetime import timedelta

    from serviceflow.domain import actions

    card = propose_booking().json()
    original_lock = actions._lock_tenant

    def delayed_lock(session, tenant_id):
        original_lock(session, tenant_id)
        booking_env.now[0] += timedelta(seconds=600)

    monkeypatch.setattr(actions, "_lock_tenant", delayed_lock)
    response = confirm_booking(card)
    assert response.status_code == 410
    assert booking_env.bookings() == []
