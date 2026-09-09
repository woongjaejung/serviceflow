from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from serviceflow.adapters.llm import ModelDecision
from serviceflow.db.models import Action


class Stub:
    def __init__(self, *decisions):
        self.decisions = list(decisions)
        self.calls = []

    def decide(self, turn_id, context, messages):
        self.calls.append((turn_id, context, messages))
        return self.decisions.pop(0)


def create(env, customer=0):
    response = env.client.post("/api/conversations", headers=env.headers(customer), json={})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def send(env, cid, message="예약해 주세요", key=None, customer=0):
    return env.client.post(
        f"/api/conversations/{cid}/messages",
        headers=env.headers(customer),
        json={"message": message, "idempotency_key": key or str(uuid4())},
    )


def proposal(env):
    return ModelDecision(
        "propose_booking",
        {
            "kind": "BOOKING_CREATE",
            "asset_id": env.assets()[0]["id"],
            "slot_id": env.slots()[0]["id"],
            "booking_id": None,
        },
    )


def test_question_proposal_customer_confirmation_and_persistence(booking_env, confirm_booking):
    env = booking_env
    stub = Stub(ModelDecision("ask_customer", {"field": "slot"}), proposal(env))
    env.app.state.llm = stub
    cid = create(env)
    asked = send(env, cid).json()
    assert asked["pending_action"] is None
    assert "09/08 09:00" in asked["turns"][-1]["assistant_text"]
    assert asked["turns"][-1]["status"] == "COMPLETED"
    view = send(env, cid, "가장 빠른 시간으로 예약해 주세요").json()
    card = view["pending_action"]
    assert card["status"] == "NEEDS_CONFIRMATION"
    assert env.bookings() == []
    assert confirm_booking(card).status_code == 200
    refreshed = env.client.get(f"/api/conversations/{cid}", headers=env.headers()).json()
    assert refreshed["pending_action"] is None
    assert refreshed["turns"][-1]["action"]["status"] == "SUCCEEDED"
    assert len(env.bookings()) == 1
    assert len(stub.calls) == 2
    assert "token" not in str(stub.calls[0][1])


def test_message_idempotency_and_new_message_invalidates_previous_card(
    booking_env, confirm_booking
):
    env = booking_env
    stub = Stub(proposal(env), ModelDecision("ask_customer", {"field": "slot"}))
    env.app.state.llm = stub
    cid = create(env)
    key = str(uuid4())
    first = send(env, cid, key=key)
    assert first.status_code == 200
    card = first.json()["pending_action"]
    duplicate = send(env, cid, key=key)
    assert duplicate.json() == first.json()
    assert len(stub.calls) == 1
    assert send(env, cid, "different", key=key).status_code == 409
    assert send(env, cid, "날짜를 다시 고를게요").status_code == 200
    assert confirm_booking(card).status_code == 409
    assert env.bookings() == []


@pytest.mark.parametrize(
    "decision",
    [
        ModelDecision("confirm_booking", {}),
        ModelDecision(
            "propose_booking",
            {"kind": "BOOKING_CREATE", "asset_id": "not-uuid", "slot_id": None, "booking_id": None},
        ),
        ModelDecision("ask_customer", {"field": "slot", "tenant_id": "forged"}),
        ModelDecision("request_handoff", {"reason": "x" * 501}),
    ],
)
def test_untrusted_model_tools_cannot_bypass_schema_or_confirm(booking_env, decision):
    env = booking_env
    env.app.state.llm = Stub(decision)
    cid = create(env)
    result = send(env, cid)
    assert result.status_code == 200, result.text
    assert result.json()["turns"][-1]["status"] == "FAILED"
    assert result.json()["pending_action"] is None
    assert env.bookings() == []


def test_model_foreign_asset_and_conversation_scope(booking_env):
    env = booking_env
    bad = proposal(env)
    bad.arguments["asset_id"] = env.assets(1)[0]["id"]
    env.app.state.llm = Stub(bad)
    cid = create(env)
    result = send(env, cid)
    assert result.json()["turns"][-1]["status"] == "FAILED"
    for index in (1, 20):
        assert (
            env.client.get(f"/api/conversations/{cid}", headers=env.headers(index)).status_code
            == 404
        )
        assert send(env, cid, customer=index).status_code == 404
        assert (
            env.client.post(
                f"/api/conversations/{cid}/handoff",
                headers=env.headers(index),
                json={"reason": "forged"},
            ).status_code
            == 404
        )
    assert env.bookings() == []


def test_handoff_blocks_old_card_and_new_conversation_ai_work(booking_env, confirm_booking):
    env = booking_env
    stub = Stub(proposal(env))
    env.app.state.llm = stub
    cid = create(env)
    card = send(env, cid).json()["pending_action"]
    handed = env.client.post(
        f"/api/conversations/{cid}/handoff",
        headers=env.headers(),
        json={"reason": "고객 직접 요청"},
    )
    assert handed.status_code == 200
    assert handed.json()["status"] == "NEEDS_HUMAN"
    assert confirm_booking(card).status_code == 409
    result = send(env, cid)
    assert result.status_code == 409
    another = env.client.post("/api/conversations", headers=env.headers(), json={})
    if another.status_code == 201:
        assert send(env, another.json()["id"]).status_code == 409
    else:
        assert another.status_code == 409
    assert len(stub.calls) == 1
    assert env.bookings() == []


def test_handoff_during_external_call_prevents_late_proposal(booking_env):
    env = booking_env
    entered = Event()
    release = Event()
    decision = proposal(env)

    class Blocking:
        def decide(self, turn_id, context, messages):
            entered.set()
            assert release.wait(5)
            return decision

    env.app.state.llm = Blocking()
    cid = create(env)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(send, env, cid)
        assert entered.wait(5)
        try:
            handed = env.client.post(
                f"/api/conversations/{cid}/handoff",
                headers=env.headers(),
                json={"reason": "처리 중 인계"},
            )
            assert handed.status_code == 200, handed.text
        finally:
            release.set()
        future.result()
    current = env.client.get(f"/api/conversations/{cid}", headers=env.headers()).json()
    assert current["status"] == "NEEDS_HUMAN"
    assert current["pending_action"] is None
    with Session(env.engine) as session:
        assert session.scalar(select(func.count()).select_from(Action)) == 0


def test_expired_model_response_cannot_create_card_even_without_new_message(booking_env):
    from datetime import timedelta

    env = booking_env
    decision = proposal(env)

    class Slow:
        def decide(self, turn_id, context, messages):
            env.now[0] += timedelta(seconds=46)
            return decision

    env.app.state.llm = Slow()
    cid = create(env)
    response = send(env, cid)
    assert response.status_code == 200, response.text
    assert response.json()["turns"][-1]["status"] == "FAILED"
    assert response.json()["pending_action"] is None
    with Session(env.engine) as session:
        assert session.scalar(select(func.count()).select_from(Action)) == 0


def test_turn_order_is_logical_even_with_same_timestamp(booking_env):
    env = booking_env
    stub = Stub(*[ModelDecision("ask_customer", {"field": "slot"}) for _ in range(4)])
    env.app.state.llm = stub
    cid = create(env)
    for text in ["첫 요청", "두 번째 요청", "세 번째 요청", "네 번째 요청"]:
        result = send(env, cid, text)
        assert result.status_code == 200
    assert [turn["user_text"] for turn in result.json()["turns"]] == [
        "첫 요청",
        "두 번째 요청",
        "세 번째 요청",
        "네 번째 요청",
    ]
    assert [m["content"] for m in stub.calls[-1][2] if m["role"] == "user"] == [
        "첫 요청",
        "두 번째 요청",
        "세 번째 요청",
        "네 번째 요청",
    ]


def test_long_handoff_reason_persists_without_database_error(booking_env):
    env = booking_env
    cid = create(env)
    response = env.client.post(
        f"/api/conversations/{cid}/handoff", headers=env.headers(), json={"reason": "가" * 500}
    )
    assert response.status_code == 200, response.text
    assert len(response.json()["handoff_reason"]) <= 500


def test_adapter_failure_replay_does_not_call_model_again(booking_env):
    from serviceflow.adapters.llm import AdapterError

    env = booking_env
    calls = []

    class Unavailable:
        def decide(self, *args):
            calls.append(1)
            raise AdapterError("MODEL_TIMEOUT")

    env.app.state.llm = Unavailable()
    cid = create(env)
    key = str(uuid4())
    first = send(env, cid, key=key)
    assert first.json()["turns"][-1]["status"] == "FAILED"
    assert send(env, cid, key=key).json() == first.json()
    assert len(calls) == 1


def test_stale_turn_cannot_clear_another_turn_expired_lease(booking_env):
    from datetime import timedelta
    from uuid import UUID

    from serviceflow.db.models import Conversation, ConversationTurn
    from serviceflow.domain.contracts import Actor
    from serviceflow.domain.conversations import finalize_turn, prepare_message

    env = booking_env
    cid = UUID(create(env))
    account = env.accounts[0]
    actor = Actor(
        tenant_id=account["tenant_id"],
        customer_id=account["customer_id"],
    )
    with Session(env.engine) as session:
        older = prepare_message(session, actor, cid, "old", str(uuid4()), env.now[0])
        session.commit()
        assert older is not None
        env.now[0] += timedelta(seconds=46)
        newer = prepare_message(session, actor, cid, "new", str(uuid4()), env.now[0])
        session.commit()
        assert newer is not None
        env.now[0] += timedelta(seconds=46)
        assert not finalize_turn(
            session,
            actor,
            older,
            "ask_customer",
            {"field": "slot"},
            env.now[0],
            confirmation_ttl_seconds=600,
        )
        session.commit()
        assert session.get(Conversation, cid).processing_token == newer.token
        assert session.get(ConversationTurn, newer.turn_id).status == "PROCESSING"


def test_saved_message_replays_after_handoff_without_model_call(booking_env):
    env = booking_env
    stub = Stub(ModelDecision("ask_customer", {"field": "slot"}))
    env.app.state.llm = stub
    cid = create(env)
    key = str(uuid4())
    first = send(env, cid, key=key).json()
    env.client.post(
        f"/api/conversations/{cid}/handoff", headers=env.headers(), json={"reason": "human"}
    )
    replay = send(env, cid, key=key)
    assert replay.status_code == 200
    assert replay.json()["turns"][0]["id"] == first["turns"][0]["id"]
    assert replay.json()["status"] == "NEEDS_HUMAN"
    assert len(stub.calls) == 1
    assert send(env, cid, key=str(uuid4())).status_code == 409


def test_missing_slot_proposal_asks_time_then_requires_explicit_confirmation(
    booking_env, confirm_booking
):
    env = booking_env
    incomplete = proposal(env)
    incomplete.arguments["slot_id"] = None
    stub = Stub(incomplete, proposal(env))
    env.app.state.llm = stub
    cid = create(env)
    key = str(uuid4())
    response = send(env, cid, "내 제품 수리를 예약하고 싶어요.", key=key).json()
    assert response["turns"][-1]["status"] == "COMPLETED"
    assert "원하시는 예약 시간을 선택" in response["turns"][-1]["assistant_text"]
    assert response["pending_action"] is None
    assert env.bookings() == []
    with Session(env.engine) as session:
        assert session.scalar(select(func.count()).select_from(Action)) == 0
    assert send(env, cid, "내 제품 수리를 예약하고 싶어요.", key=key).json() == response
    assert len(stub.calls) == 1
    selected = send(env, cid, "가장 빠른 시간으로 예약해 주세요").json()
    assert selected["pending_action"]["status"] == "NEEDS_CONFIRMATION"
    assert env.bookings() == []
    assert confirm_booking(selected["pending_action"]).status_code == 200
    assert len(env.bookings()) == 1


@pytest.mark.parametrize("invalid", ["foreign_asset", "unexpected_booking"])
def test_missing_slot_does_not_hide_other_invalid_booking_arguments(booking_env, invalid):
    env = booking_env
    incomplete = proposal(env)
    incomplete.arguments["slot_id"] = None
    if invalid == "foreign_asset":
        incomplete.arguments["asset_id"] = env.assets(1)[0]["id"]
    else:
        incomplete.arguments["booking_id"] = str(uuid4())
    env.app.state.llm = Stub(incomplete)
    response = send(env, create(env)).json()
    assert response["turns"][-1]["status"] == "FAILED"
    assert response["pending_action"] is None
    assert env.bookings() == []
