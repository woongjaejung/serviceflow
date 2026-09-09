from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from serviceflow.adapters.llm import ModelDecision
from serviceflow.db.models import Action

pytestmark = pytest.mark.integration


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


def send(env, conversation_id, message="예약 시간을 알려 주세요", customer=0):
    return env.client.post(
        f"/api/conversations/{conversation_id}/messages",
        headers=env.headers(customer),
        json={"message": message, "idempotency_key": str(uuid4())},
    )


def booking_change(env, *, booking_id, asset_id=None):
    return ModelDecision(
        "propose_booking",
        {
            "kind": "BOOKING_CHANGE",
            "asset_id": asset_id or env.assets()[0]["id"],
            "slot_id": None,
            "booking_id": booking_id,
        },
    )


def offered(slots):
    return [
        {
            "id": slot["id"],
            "starts_at": datetime.fromisoformat(slot["starts_at"]).isoformat(),
            "available": True,
        }
        for slot in slots[:5]
    ]


def action_count(env):
    with Session(env.engine) as session:
        return session.scalar(select(func.count()).select_from(Action))


def test_active_owned_change_missing_slot_asks_for_time_without_action(
    booking_env, propose_booking, confirm_booking
):
    env = booking_env
    original = confirm_booking(propose_booking().json()).json()["result"]
    before = env.bookings()
    env.app.state.llm = Stub(booking_change(env, booking_id=original["booking_id"]))

    response = send(env, create(env)).json()

    assert response["turns"][-1]["status"] == "COMPLETED"
    assert "예약 시간" in response["turns"][-1]["assistant_text"]
    assert response["pending_action"] is None
    assert env.bookings() == before
    assert action_count(env) == 1


@pytest.mark.parametrize(
    "case",
    [
        "missing_booking",
        "foreign_booking_same_tenant",
        "foreign_booking_other_tenant",
        "wrong_asset",
        "cancelled_booking",
    ],
)
def test_invalid_change_missing_slot_stays_failed_without_action(
    case, booking_env, propose_booking, confirm_booking
):
    env = booking_env
    own = confirm_booking(propose_booking().json()).json()["result"]
    booking_id = own["booking_id"]
    asset_id = env.assets()[0]["id"]

    if case.startswith("foreign_booking"):
        foreign_customer = 1 if case.endswith("same_tenant") else 20
        foreign = confirm_booking(
            propose_booking(customer=foreign_customer).json(), customer=foreign_customer
        )
        booking_id = foreign.json()["result"]["booking_id"]
    elif case == "wrong_asset":
        asset_id = env.assets(1)[0]["id"]
    elif case == "cancelled_booking":
        cancelled = confirm_booking(
            propose_booking(kind="BOOKING_CANCEL", booking_id=booking_id).json()
        )
        assert cancelled.status_code == 200, cancelled.text
    elif case == "missing_booking":
        booking_id = str(uuid4())

    before = list(env.bookings())
    before_actions = action_count(env)
    env.app.state.llm = Stub(booking_change(env, booking_id=booking_id, asset_id=asset_id))
    response = send(env, create(env)).json()

    assert response["turns"][-1]["status"] == "FAILED"
    assert response["pending_action"] is None
    assert env.bookings() == before
    assert action_count(env) == before_actions


def test_list_slots_survives_app_recreation_and_is_sent_with_current_slots(booking_env):
    from fastapi.testclient import TestClient

    from serviceflow.api.main import create_app
    from serviceflow.settings import Settings

    env = booking_env
    listed = Stub(ModelDecision("list_slots", {}))
    env.app.state.llm = listed
    conversation_id = create(env)
    assert send(env, conversation_id).status_code == 200
    expected = offered(listed.calls[0][1]["slots"])

    recreated = create_app(
        Settings(
            database_url=env.engine.url.render_as_string(hide_password=False),
            environment="test",
            _env_file=None,
        ),
        clock=lambda: env.now[0],
    )
    followup = Stub(ModelDecision("ask_customer", {"field": "clarify"}))
    with TestClient(recreated) as client:
        recreated.state.llm = followup
        response = client.post(
            f"/api/conversations/{conversation_id}/messages",
            headers=env.headers(),
            json={"message": "다음 단계는 무엇인가요?", "idempotency_key": str(uuid4())},
        )
    assert response.status_code == 200, response.text
    assert followup.calls[0][1]["displayed_slots"] == expected
    assert followup.calls[0][1]["slots"] == listed.calls[0][1]["slots"]


def test_asked_slot_keeps_original_order_and_availability_despite_forged_uuid(
    booking_env, propose_booking, confirm_booking
):
    env = booking_env
    original_slots = env.slots()
    stub = Stub(
        ModelDecision("ask_customer", {"field": "slot"}),
        ModelDecision("ask_customer", {"field": "clarify"}),
    )
    env.app.state.llm = stub
    conversation_id = create(env)
    assert send(env, conversation_id).status_code == 200
    card = propose_booking(slot_id=original_slots[0]["id"]).json()
    assert confirm_booking(card).status_code == 200

    response = send(env, conversation_id, f"위조된 선택 {uuid4()}로 예약해 주세요")

    assert response.status_code == 200, response.text
    expected = offered(original_slots)
    expected[0]["available"] = False
    context = stub.calls[1][1]
    assert context["displayed_slots"] == expected
    assert context["slots"] == [
        {"id": slot["id"], "starts_at": datetime.fromisoformat(slot["starts_at"]).isoformat()}
        for slot in env.slots()
    ]
    assert context["displayed_slots"][0]["id"] == original_slots[0]["id"]


def test_refreshed_slot_list_replaces_the_previous_displayed_choices(
    booking_env, propose_booking, confirm_booking
):
    env = booking_env
    original_slots = env.slots()
    stub = Stub(
        ModelDecision("list_slots", {}),
        ModelDecision("list_slots", {}),
        ModelDecision("ask_customer", {"field": "clarify"}),
    )
    env.app.state.llm = stub
    conversation_id = create(env)
    assert send(env, conversation_id, "가능한 시간을 보여 주세요").status_code == 200
    assert (
        confirm_booking(propose_booking(slot_id=original_slots[0]["id"]).json()).status_code == 200
    )
    assert send(env, conversation_id, "가능한 시간을 새로 보여 주세요").status_code == 200
    expected = offered(env.slots())

    response = send(env, conversation_id, "이제 선택할게요")

    assert response.status_code == 200, response.text
    assert stub.calls[2][1]["displayed_slots"] == expected
    assert original_slots[0]["id"] not in [slot["id"] for slot in expected]


def test_new_conversation_has_no_displayed_slot_list_from_another_conversation(booking_env):
    env = booking_env
    stub = Stub(
        ModelDecision("list_slots", {}),
        ModelDecision("ask_customer", {"field": "clarify"}),
    )
    env.app.state.llm = stub
    assert send(env, create(env), "가능한 시간을 보여 주세요").status_code == 200

    response = send(env, create(env), "어떤 정보를 알려 드릴까요?")

    assert response.status_code == 200, response.text
    assert stub.calls[1][1].get("displayed_slots") is None
