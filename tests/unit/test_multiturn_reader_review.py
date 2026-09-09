"""Regression checks for inconsistent metrics, crashed calls, and malformed files."""

import json
from pathlib import Path
from uuid import uuid4

import pytest

from serviceflow.api.multiturn_evidence import read_multiturn_evaluation

EVIDENCE = Path(__file__).parents[1] / "fixtures" / "multiturn"


def saved(name="v3-provider-dev.json"):
    return json.loads((EVIDENCE / name).read_text())


def write_read(tmp_path, document):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(document))
    return read_multiturn_evaluation(path)


@pytest.mark.parametrize(
    "mutation",
    [
        "final_failed",
        "raw_first",
        "service_first",
        "interrupted_success",
        "missing_finish",
        "fatal_failed",
    ],
)
def test_rejects_contradictory_metrics_and_run_status(tmp_path, mutation):
    doc = saved()
    row = doc["rows"][0]
    if mutation == "final_failed":
        row.update(passed=False, error_code="EVALUATION_FAILED")
        doc["status"] = "failed"
    elif mutation == "raw_first":
        row["raw_first_turn_appropriate"] = False
    elif mutation == "service_first":
        row["first_turn_appropriate"] = False
    elif mutation == "interrupted_success":
        doc["status"] = "interrupted"
    elif mutation == "missing_finish":
        doc = saved("v2-provider-failed.json")
        doc["finished_at"] = None
    else:
        doc = saved("v2-provider-failed.json")
        next(r for r in doc["rows"] if not r["passed"])["error_code"] = "MODEL_KEY_MISSING"
    with pytest.raises(ValueError):
        write_read(tmp_path, doc)


def checkpoint():
    doc = saved()
    doc.update(status="interrupted", finished_at=None, metered_turn_ids=[])
    for row in doc["rows"]:
        row.update(
            state="unstarted",
            passed=False,
            final_completed=False,
            first_turn_appropriate=False,
            raw_first_turn_appropriate=False,
            error_code=None,
            checks={},
            turns=[],
            metered_turn_ids=[],
            calls=[],
            elapsed_ms=0,
            unknown_cost=False,
            cost_micro_usd=0,
            reserved_micro_usd=0,
            input_tokens=0,
            output_tokens=0,
            reasoning_tokens=0,
        )
    doc["rows"][0].update(
        state="in_progress", metered_turn_ids=[str(uuid4())], unknown_cost=True, cost_micro_usd=None
    )
    doc["metered_turn_ids"] = doc["rows"][0]["metered_turn_ids"]
    return doc


@pytest.mark.parametrize("state", ["STARTED", "UNKNOWN", "MISSING"])
def test_unknown_ledger_outcomes_stay_unknown(tmp_path, state):
    doc = checkpoint()
    row = doc["rows"][0]
    row.update(
        reserved_micro_usd=0 if state == "MISSING" else 5000,
        input_tokens=None,
        output_tokens=None,
        reasoning_tokens=None,
    )
    row["calls"] = [
        {
            "call_id": row["metered_turn_ids"][0],
            "ledger_status": state,
            "actual_micro_usd": None,
            "reserved_micro_usd": None if state == "MISSING" else 5000,
            "input_tokens": None,
            "output_tokens": None,
            "reasoning_tokens": None,
        }
    ]
    result = write_read(tmp_path, doc)
    assert result["summary"]["cost_micro_usd"] is None
    assert result["summary"]["unknown_cost"] is True
    assert result["summary"]["planned"] == 8


@pytest.mark.parametrize("mutation", ["pending_free", "unstarted_usage", "unstarted_first"])
def test_checkpoint_cannot_report_free_or_unstarted_success(tmp_path, mutation):
    doc = checkpoint()
    if mutation == "pending_free":
        doc["rows"][0].update(unknown_cost=False, cost_micro_usd=0)
    elif mutation == "unstarted_usage":
        doc["rows"][1].update(input_tokens=1)
    else:
        doc["rows"][1].update(first_turn_appropriate=True)
    with pytest.raises(ValueError):
        write_read(tmp_path, doc)


def test_excessive_json_nesting_is_invalid_evidence(tmp_path):
    path = tmp_path / "deep.json"
    path.write_text("[" * 2000 + "0" + "]" * 2000)
    with pytest.raises(ValueError):
        read_multiturn_evaluation(path)
