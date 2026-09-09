from uuid import uuid4


def propose(env, customer=0, **overrides):
    return env.client.post(
        "/api/replacements",
        headers=env.headers(customer),
        json={
            "asset_id": env.assets(customer)[0]["id"],
            "part": "filter",
            "destination": "demo-home",
            "idempotency_key": str(uuid4()),
            **overrides,
        },
    )


def test_proposal_and_confirmation_are_separate_and_queued(booking_env, confirm_booking):
    env = booking_env
    initial = env.client.get("/api/inventory", headers=env.headers())
    assert initial.status_code == 200
    card = propose(env)
    assert card.status_code == 201, card.text
    assert env.client.get("/api/inventory", headers=env.headers()).json() == initial.json()
    assert env.client.get("/api/replacements", headers=env.headers()).json() == []
    queued = confirm_booking(card.json())
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "QUEUED"
    assert confirm_booking(card.json()).json() == queued.json()
    rows = env.client.get("/api/replacements", headers=env.headers()).json()
    assert len(rows) == 1 and rows[0]["status"] == "QUEUED"
    assert rows[0]["external_id"] is None
    stock = next(
        x
        for x in env.client.get("/api/inventory", headers=env.headers()).json()
        if x["part"] == "filter"
    )
    assert stock["available"] == 9 and stock["reserved"] == 1


def test_replacement_scope_payload_and_duplicate_guard(booking_env, confirm_booking):
    env = booking_env
    assert env.client.get("/api/inventory").status_code == 401
    assert propose(env, asset_id=env.assets(1)[0]["id"]).status_code == 404
    assert propose(env, part="arbitrary").status_code == 422
    assert propose(env, destination="real-address").status_code == 422
    assert propose(env, url="https://example.com").status_code == 422
    key = str(uuid4())
    card = propose(env, idempotency_key=key).json()
    assert propose(env, idempotency_key=key).json() == card
    assert propose(env, idempotency_key=key, part="motor").status_code == 409
    assert confirm_booking(card, customer=1).status_code == 404
    assert confirm_booking(card).status_code == 200
    assert propose(env).status_code == 409
    assert env.client.get("/api/replacements", headers=env.headers(1)).json() == []
    assert env.client.get("/api/replacements", headers=env.headers(20)).json() == []


def test_conversation_replacement_requires_confirmation_and_respects_handoff(
    booking_env, confirm_booking
):
    from serviceflow.adapters.shipping import ShippingResult
    from serviceflow.worker import jobs

    env = booking_env

    def conversation(index):
        return env.client.post("/api/conversations", headers=env.headers(index), json={}).json()[
            "id"
        ]

    def send(cid, index):
        return env.client.post(
            f"/api/conversations/{cid}/messages",
            headers=env.headers(index),
            json={
                "message": "내 필터 부품을 집으로 교체 접수해 줘",
                "idempotency_key": str(uuid4()),
            },
        ).json()

    first = conversation(0)
    card = send(first, 0)["pending_action"]
    assert card["kind"] == "PART_REPLACEMENT"
    env.client.post(
        f"/api/conversations/{first}/handoff", headers=env.headers(), json={"reason": "human"}
    )
    assert confirm_booking(card).status_code == 409
    second = conversation(1)
    card = send(second, 1)["pending_action"]
    assert confirm_booking(card, customer=1).json()["status"] == "QUEUED"
    env.client.post(
        f"/api/conversations/{second}/handoff", headers=env.headers(1), json={"reason": "human"}
    )
    assert confirm_booking(card, customer=1).json()["status"] == "QUEUED"

    class Accepted:
        def lookup(self, request):
            return ShippingResult("ACCEPTED", external_id="existing-receipt")

        def submit(self, request):
            raise AssertionError("Must not resubmit an accepted request")

    assert jobs.run_once(env.engine, Accepted(), lambda: env.now[0])
    view = env.client.get(f"/api/conversations/{second}", headers=env.headers(1)).json()
    assert view["status"] == "NEEDS_HUMAN"
    assert view["turns"][-1]["action"]["status"] == "SUCCEEDED"


def test_replacement_confirmation_rechecks_policy_time_and_payload(booking_env, confirm_booking):
    from datetime import timedelta
    from uuid import UUID

    from sqlalchemy.orm import Session

    from serviceflow.db.models import Asset

    env = booking_env
    card = propose(env).json()
    assert confirm_booking(card, payload_hash="0" * 64).status_code == 409
    env.now[0] += timedelta(seconds=600)
    assert confirm_booking(card).status_code == 410
    card = propose(env).json()
    with Session(env.engine) as session:
        asset = session.get(Asset, UUID(env.assets()[0]["id"]))
        asset.purchased_at = env.now[0] - timedelta(days=366)
        session.commit()
    assert confirm_booking(card).status_code == 409
    assert env.client.get("/api/replacements", headers=env.headers()).json() == []
