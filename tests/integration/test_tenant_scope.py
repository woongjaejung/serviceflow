from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.integration


def test_demo_membership_controls_scope_and_unknown_credentials_fail(booking_env):
    env = booking_env
    assert len(env.accounts) == 40
    assert len({a["tenant_id"] for a in env.accounts}) == 2
    assert env.client.get("/api/me", headers={"Authorization": "Bearer unknown"}).status_code == 401
    me = env.client.get("/api/me", headers=env.headers()).json()
    assert me["tenant_id"] == str(env.accounts[0]["tenant_id"])
    assert me["customer_id"] == str(env.accounts[0]["customer_id"])
    assert len(env.assets()) == 1
    assert env.assets()[0]["id"] != env.assets(1)[0]["id"]


def test_other_customers_and_tenants_cannot_read_or_confirm_objects(
    booking_env, propose_booking, confirm_booking
):
    env = booking_env
    foreign = next(
        i for i, a in enumerate(env.accounts) if a["tenant_id"] != env.accounts[0]["tenant_id"]
    )
    owned_card = propose_booking().json()
    for other in (1, foreign):
        response = propose_booking(asset_id=env.assets(other)[0]["id"])
        assert response.status_code == 404, response.text
        assert (
            env.client.get(
                f"/api/actions/{owned_card['id']}", headers=env.headers(other)
            ).status_code
            == 404
        )
        assert confirm_booking(owned_card, customer=other).status_code == 404
        assert (
            env.client.get(
                "/api/eligibility",
                params={"asset_id": env.assets()[0]["id"], "part": "filter"},
                headers=env.headers(other),
            ).status_code
            == 404
        )
    assert propose_booking(slot_id=env.slots(foreign)[0]["id"]).status_code == 404
    assert env.bookings() == []
    assert confirm_booking(owned_card).status_code == 200
    assert env.bookings(1) == []
    assert env.bookings(foreign) == []


def test_forged_tenant_fields_and_replacement_execution_are_rejected(booking_env):
    env = booking_env
    base = {
        "kind": "BOOKING_CREATE",
        "asset_id": env.assets()[0]["id"],
        "slot_id": env.slots()[0]["id"],
        "idempotency_key": "forged",
    }
    assert (
        env.client.post(
            "/api/actions", headers=env.headers(), json={**base, "tenant_id": str(uuid4())}
        ).status_code
        == 422
    )
    assert (
        env.client.post(
            "/api/actions", headers=env.headers(), json={**base, "kind": "REPLACEMENT"}
        ).status_code
        == 422
    )
    assert env.bookings() == []


def test_foreign_slot_link_is_rejected_by_database_itself(booking_env):
    env = booking_env
    foreign = next(
        i for i, a in enumerate(env.accounts) if a["tenant_id"] != env.accounts[0]["tenant_id"]
    )
    with pytest.raises(IntegrityError):
        with env.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO bookings "
                    "(id,tenant_id,customer_id,asset_id,slot_id,status,version) "
                    "VALUES (:id,:tenant,:customer,:asset,:slot,'ACTIVE',1)"
                ),
                {
                    "id": uuid4(),
                    "tenant": env.accounts[0]["tenant_id"],
                    "customer": env.accounts[0]["customer_id"],
                    "asset": env.assets()[0]["id"],
                    "slot": env.slots(foreign)[0]["id"],
                },
            )


def test_slot_and_asset_unique_constraints_survive_direct_database_write(
    booking_env, propose_booking, confirm_booking
):
    env = booking_env
    slot = env.slots()[0]["id"]
    card = propose_booking(slot_id=slot).json()
    assert confirm_booking(card).status_code == 200
    for customer, asset, new_slot in [
        (1, env.assets(1)[0]["id"], slot),
        (0, env.assets()[0]["id"], env.slots()[0]["id"]),
    ]:
        with pytest.raises(IntegrityError):
            with env.engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO bookings "
                        "(id,tenant_id,customer_id,asset_id,slot_id,status,version) "
                        "VALUES (:id,:tenant,:customer,:asset,:slot,'ACTIVE',1)"
                    ),
                    {
                        "id": uuid4(),
                        "tenant": env.accounts[customer]["tenant_id"],
                        "customer": env.accounts[customer]["customer_id"],
                        "asset": asset,
                        "slot": new_slot,
                    },
                )


def test_foreign_asset_owner_link_rejected_by_database(booking_env):
    env = booking_env
    with pytest.raises(IntegrityError):
        with env.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO bookings "
                    "(id,tenant_id,customer_id,asset_id,slot_id,status,version) "
                    "VALUES (:id,:tenant,:customer,:asset,:slot,'ACTIVE',1)"
                ),
                {
                    "id": uuid4(),
                    "tenant": env.accounts[0]["tenant_id"],
                    "customer": env.accounts[0]["customer_id"],
                    "asset": env.assets(1)[0]["id"],
                    "slot": env.slots()[0]["id"],
                },
            )


@pytest.mark.parametrize(
    "status,days,eligible",
    [
        ("SUCCEEDED", 29, False),
        ("SUCCEEDED", 30, True),
        ("FAILED", 1, True),
        ("QUEUED", 90, False),
        ("EXECUTING", 90, False),
        ("UNKNOWN_EXTERNAL_RESULT", 90, False),
    ],
)
def test_replacement_history_policy_reads_real_database(status, days, eligible, booking_env):
    env = booking_env
    asset = env.assets()[0]["id"]
    with env.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO replacement_records "
                "(id,tenant_id,customer_id,asset_id,part,status,confirmed_at) "
                "VALUES (:id,:tenant,:customer,:asset,:part,:status,:confirmed_at)"
            ),
            {
                "id": uuid4(),
                "tenant": env.accounts[0]["tenant_id"],
                "customer": env.accounts[0]["customer_id"],
                "asset": asset,
                "part": "filter",
                "status": status,
                "confirmed_at": env.now[0] - timedelta(days=days),
            },
        )
    response = env.client.get(
        "/api/eligibility", headers=env.headers(), params={"asset_id": asset, "part": "filter"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["eligible"] is eligible
    assert response.json()["policy_version"] == "demo-v1"
    assert (
        env.client.get(
            "/api/eligibility",
            headers=env.headers(),
            params={"asset_id": asset, "part": "other-part"},
        ).json()["eligible"]
        is True
    )


def test_repeated_seed_preserves_booking_and_customer_data(
    booking_env, propose_booking, confirm_booking
):
    from sqlalchemy.orm import Session

    from serviceflow.db.seed import seed_demo

    env = booking_env
    card = propose_booking().json()
    assert confirm_booking(card).status_code == 200
    bookings_before = env.bookings()
    slots_before = env.slots()
    with Session(env.engine) as session:
        seed_demo(session, env.now[0] + timedelta(days=10))
        session.commit()
    assert env.bookings() == bookings_before
    assert env.slots() == slots_before
