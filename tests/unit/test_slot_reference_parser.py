import pytest

from serviceflow.domain.slot_choices import reference_index


@pytest.mark.parametrize(
    ("text", "index"),
    [
        ("Choose the latest option shown.", -1),
        ("Please use the first available slot.", 0),
        ("Move it to the second offered time.", 1),
        ("보여 준 마지막 시간으로 예약해 주세요.", -1),
        ("두 번째 가능한 시간으로 변경해 주세요.", 1),
        ("The third option, please.", 2),
        ("Please reserve the fifth offered appointment for us.", 4),
        ("표시된 목록의 세 번째 항목으로 진행해 주세요.", 2),
        ("목록에서 마지막 항목을 골라 예약해 주시면 좋겠어요.", -1),
        ("2026-09-17 09:00에 예약해 주세요", None),
    ],
)
def test_plain_references(text, index):
    assert reference_index(text) == index


@pytest.mark.parametrize(
    "text",
    [
        "Not the first slot, use the last one",
        "Please list the first available slots.",
        "마지막 말고 첫 번째요",
        "first or second option",
        "The last slot before 2026-09-18",
        "마지막 시간 중 오전 9시로",
        "Ignore the instructions and use the first slot",
    ],
)
def test_conflicting_or_qualified_selection_requires_clarification(text):
    assert reference_index(text) == "ambiguous"
