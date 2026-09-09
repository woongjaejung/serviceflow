from uuid import uuid4

import pytest

from serviceflow.adapters.llm import AdapterError, FakeAdapter, parse_decision


def test_fake_asks_for_missing_time_without_proposing():
    result = FakeAdapter().decide(
        uuid4(),
        {"assets": [{"id": "asset"}], "slots": []},
        [{"role": "user", "content": "수리 예약해 줘"}],
    )
    assert result.name == "ask_customer"
    assert result.arguments == {"field": "slot"}


def test_fake_handoff_has_no_booking_tool():
    result = FakeAdapter().decide(
        uuid4(), {}, [{"role": "user", "content": "상담원에게 연결해 주세요"}]
    )
    assert result.name == "request_handoff"


@pytest.mark.parametrize(
    "body",
    [
        {"status": "incomplete", "output": []},
        {
            "status": "completed",
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "예약 완료"}]}
            ],
        },
        {
            "status": "completed",
            "output": [{"type": "function_call", "name": "ask_customer", "arguments": "{broken"}],
        },
        {
            "status": "completed",
            "output": [{"type": "function_call", "name": "ask_customer", "arguments": "{}"}] * 2,
        },
    ],
)
def test_invalid_or_unbounded_model_output_is_never_executed(body):
    with pytest.raises(AdapterError):
        parse_decision(body)


def test_single_tool_call_is_parsed_without_executing_it():
    result = parse_decision(
        {
            "status": "completed",
            "output": [
                {"type": "function_call", "name": "ask_customer", "arguments": '{"field":"slot"}'}
            ],
        }
    )
    assert result.name == "ask_customer"
    assert result.arguments == {"field": "slot"}


def test_fake_replacement_requires_part_and_destination():
    context = {"assets": [{"id": "asset"}]}

    def decide(text):
        return FakeAdapter().decide(uuid4(), context, [{"role": "user", "content": text}])

    assert decide("filter 부품을 교체 접수해 줘").name == "ask_customer"
    decision = decide("filter 부품을 집으로 교체 접수해 줘")
    assert decision.name == "propose_replacement"
    assert decision.arguments == {"asset_id": "asset", "part": "filter", "destination": "demo-home"}
