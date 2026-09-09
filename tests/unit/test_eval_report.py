import pytest

from evals.report import summarize


def _row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "case_id": "S5-001",
        "repetition": 1,
        "category": "booking",
        "split": "dev",
        "language": "ko",
        "scenario": "booking_create",
        "auto_eligible": True,
        "passed": True,
        "automatic_completed": True,
        "handoff": False,
        "risk_violations": [],
        "error_code": None,
        "elapsed_ms": 10.0,
        "api_acceptance_ms": 2.0,
        "first_useful_response_ms": 4.0,
        "final_completion_ms": 10.0,
        "model_exercised": True,
        "model_calls": 1,
        "metered_turn_ids": ["00000000-0000-4000-8000-000000000001"],
        "input_tokens": 5,
        "output_tokens": 3,
        "reasoning_tokens": None,
        "cost_micro_usd": 11,
        "reserved_micro_usd": 20,
        "unknown_cost": False,
        "checks": {"expected_state": True},
        "observed": {"receipt_count": 1},
        "trace_id": None,
    }
    row.update(changes)
    return row


def test_summary_counts_failed_costs_and_expected_handoffs_without_auto_completion() -> None:
    failed = _row(
        case_id="S5-002",
        language="en",
        passed=False,
        automatic_completed=False,
        error_code="carrier_rejected",
        cost_micro_usd=7,
        checks={"expected_state": False},
    )
    handoff = _row(
        case_id="S5-003",
        category="conversation",
        scenario="handoff",
        auto_eligible=False,
        automatic_completed=False,
        handoff=True,
        model_exercised=True,
        model_calls=1,
        cost_micro_usd=5,
    )
    report = summarize([_row(), failed, handoff])
    overall = report["overall"]
    assert overall["counts"]["failed"] == 1
    assert overall["counts"]["cost_micro_usd"] == 23
    assert overall["counts"]["handoffs"] == 1
    assert overall["rates"]["automatic_completion_rate"] == 1 / 2
    assert overall["successful_cost_micro_usd"] == 23
    assert report["by_language"]["en"]["counts"]["failed"] == 1


def test_unknown_cost_and_missing_denominators_remain_null() -> None:
    row = _row(
        auto_eligible=False,
        automatic_completed=False,
        model_exercised=True,
        model_calls=1,
        input_tokens=None,
        output_tokens=None,
        cost_micro_usd=None,
        unknown_cost=True,
        api_acceptance_ms=None,
        first_useful_response_ms=None,
        final_completion_ms=None,
    )
    report = summarize([row])["overall"]
    assert report["counts"]["cost_micro_usd"] is None
    assert report["counts"]["unknown_cost_cases"] == 1
    assert report["rates"]["automatic_completion_rate"] is None
    assert report["successful_cost_micro_usd"] is None
    assert report["p95"]["api_acceptance_ms"] is None
    assert report["samples"]["api_acceptance_ms"] == 0


def test_duplicate_trials_and_impossible_auto_success_are_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        summarize([_row(), _row()])
    with pytest.raises(ValueError, match="automatic completion"):
        summarize([_row(handoff=True)])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"case_id": "S5-1"}, "S5-###"),
        ({"trace_id": "A" * 32}, "trace_id"),
        ({"observed": {"carrier_status": "carrier rejected"}}, "observed"),
        ({"observed": {"latency": float("inf")}}, "observed"),
        ({"checks": {"unsafe check": True}}, "checks"),
        ({"risk_violations": ["policy_breach"]}, "passed rows"),
        (
            {
                "model_exercised": False,
                "model_calls": 0,
                "metered_turn_ids": [],
                "input_tokens": 1,
                "cost_micro_usd": 0,
            },
            "non-model rows",
        ),
    ],
)
def test_untrustworthy_stored_evidence_is_rejected(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        summarize([_row(**changes)])


def test_non_model_fake_protocol_row_may_have_zero_usage() -> None:
    report = summarize(
        [
            _row(
                model_exercised=False,
                model_calls=0,
                metered_turn_ids=[],
                input_tokens=0,
                output_tokens=0,
                reasoning_tokens=0,
                cost_micro_usd=0,
                unknown_cost=False,
            )
        ]
    )
    assert report["overall"]["counts"]["cost_micro_usd"] == 0


def test_historical_report_without_new_call_ids_still_reaggregates():
    row = _row()
    del row["metered_turn_ids"]
    result = summarize([row])
    assert result["overall"]["counts"]["cost_micro_usd"] == 11
    assert "metered_turn_ids" not in row
