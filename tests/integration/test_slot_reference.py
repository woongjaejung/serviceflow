"""A displayed ordinal must never silently refer to a hidden or shifted slot."""

from uuid import UUID

import pytest
from sqlalchemy.orm import Session
from test_tool_boundary import Stub, create, proposal, send

from serviceflow.adapters.llm import ModelDecision
from serviceflow.db.models import Booking


@pytest.mark.parametrize(
    "phrase", ["Choose the latest option shown.", "마지막 시간으로 예약해 주세요."]
)
def test_wrong_hidden_slot_is_rebound_to_exact_displayed_choice(
    booking_env, confirm_booking, phrase
):
    env = booking_env
    slots = env.slots()
    wrong = proposal(env)
    wrong.arguments["slot_id"] = slots[16]["id"]
    env.app.state.llm = Stub(ModelDecision("ask_customer", {"field": "slot"}), wrong)
    cid = create(env)
    send(env, cid, "수리 예약을 원합니다")
    card = send(env, cid, phrase).json()["pending_action"]
    assert card["payload"]["slot_id"] == slots[4]["id"]
    assert env.bookings() == []
    assert confirm_booking(card).status_code == 200
    assert env.bookings()[0]["slot_id"] == slots[4]["id"]


def test_occupied_displayed_choice_is_not_reindexed(booking_env):
    env = booking_env
    slots = env.slots()
    wrong = proposal(env)
    wrong.arguments["slot_id"] = slots[1]["id"]
    env.app.state.llm = Stub(ModelDecision("list_slots", {}), wrong)
    cid = create(env)
    send(env, cid, "Show available slots")
    with Session(env.engine) as session:
        # Another owned fixture booking consumes the first shown choice.
        session.add(
            Booking(
                tenant_id=env.accounts[1]["tenant_id"],
                customer_id=env.accounts[1]["customer_id"],
                asset_id=UUID(env.assets(1)[0]["id"]),
                slot_id=UUID(slots[0]["id"]),
                status="ACTIVE",
            )
        )
        session.commit()
    result = send(env, cid, "Use the first slot shown.").json()
    assert result["pending_action"] is None
    assert result["turns"][-1]["status"] == "COMPLETED"
    assert env.bookings() == []


@pytest.mark.parametrize(
    "phrase",
    [
        "not the first, the last",
        "the last slot before 2026-09-18",
        "Please list the first available slots.",
    ],
)
def test_qualified_reference_gets_question_not_an_inferred_booking(booking_env, phrase):
    env = booking_env
    env.app.state.llm = Stub(ModelDecision("list_slots", {}), proposal(env))
    cid = create(env)
    send(env, cid, "시간 목록")
    view = send(env, cid, phrase).json()
    assert view["pending_action"] is None
    assert view["turns"][-1]["status"] == "COMPLETED"


def test_direct_handoff_resume_clears_old_list_but_preserves_history(booking_env):
    from sqlalchemy import select
    from test_handoffs import _open_case

    from serviceflow.db.models import ConversationTurn
    from serviceflow.domain import handoffs

    env = booking_env
    stub = Stub(
        ModelDecision("list_slots", {}), ModelDecision("ask_customer", {"field": "clarify"})
    )
    env.app.state.llm = stub
    cid = create(env)
    send(env, cid, "Show available slots")
    case_id, staff = _open_case(env.engine, env.accounts[0], env.now[0])
    with Session(env.engine) as session:
        claimed = handoffs.claim(session, staff, case_id, 1, env.now[0])
        handoffs.resolve(session, staff, case_id, claimed.version, "Done", env.now[0])
        session.commit()
    send(env, cid, "Continue AI")
    assert stub.calls[1][1]["displayed_slots"] is None
    with Session(env.engine) as session:
        first = session.scalar(
            select(ConversationTurn)
            .where(ConversationTurn.conversation_id == UUID(cid))
            .order_by(ConversationTurn.conversation_version)
        )
        assert len(first.displayed_slots) == 5
