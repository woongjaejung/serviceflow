"""Read-only multi-turn evidence validation never exposes journey contents."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from serviceflow.api.multiturn_evidence import read_multiturn_evaluation

EVIDENCE = Path(__file__).parents[1] / "fixtures" / "multiturn"


@pytest.mark.parametrize(
    "name, version",
    [
        ("v1-provider-dev.json", "multiturn-v1"),
        ("v1-provider-failed.json", "multiturn-v1"),
        ("v1-scripted.json", "multiturn-v1"),
        ("v2-provider-dev.json", "multiturn-v2"),
        ("v2-provider-failed.json", "multiturn-v2"),
        ("v3-provider-dev.json", "multiturn-v3"),
        ("v3-provider-full.json", "multiturn-v3"),
        ("v2-scripted-dev.json", "multiturn-v2"),
        ("v2-scripted-full.json", "multiturn-v2"),
        ("v3-scripted-dev.json", "multiturn-v3"),
    ],
)
def test_synthetic_report_shapes_are_accepted_and_summary_is_recomputed(
    tmp_path: Path, name: str, version: str
):
    """Catches accepting the forged document summary instead of row aggregates."""
    document = json.loads((EVIDENCE / name).read_text(encoding="utf-8"))
    document["summary"] = {"forged": True}
    path = tmp_path / f"descriptive-{name}"
    path.write_text(json.dumps(document), encoding="utf-8")

    result = read_multiturn_evaluation(path)

    assert result["catalog_version"] == version
    assert result["summary"]["planned"] == document["planned_journeys"]
    assert "forged" not in result["summary"]
    assert set(result) == {
        "run_id",
        "started_at",
        "finished_at",
        "catalog_version",
        "catalog_sha256",
        "source_sha256",
        "mode",
        "adapter_kind",
        "model",
        "reasoning",
        "status",
        "selection",
        "planned_journeys",
        "summary",
        "failures",
    }
    rendered = json.dumps(result, ensure_ascii=False)
    for forbidden in (
        "assistant_text",
        "customer_id",
        "booking_id",
        '"turns"',
        '"observed"',
        '"payload"',
        '"calls"',
    ):
        assert forbidden not in rendered


@pytest.mark.parametrize(
    "mutate",
    [
        lambda doc: doc.__setitem__("schema_version", True),
        lambda doc: doc.__setitem__("catalog_sha256", "0" * 64),
        lambda doc: doc.__setitem__("planned_journeys", 99),
        lambda doc: doc["rows"].pop(),
        lambda doc: doc["rows"][0].__setitem__("state", "invalid"),
        lambda doc: doc["rows"][0].__setitem__("cost_micro_usd", float("nan")),
        lambda doc: doc["rows"][0].__setitem__("input_tokens", True),
        lambda doc: doc.__setitem__("metered_turn_ids", [doc["metered_turn_ids"][0]] * 2),
    ],
)
def test_malformed_rows_are_rejected_without_type_crashes(tmp_path: Path, mutate):
    """Catches permissive parsing of malformed or contradictory evidence."""
    document = json.loads((EVIDENCE / "v2-scripted-dev.json").read_text(encoding="utf-8"))
    mutate(document)
    path = tmp_path / "malformed.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError):
        read_multiturn_evaluation(path)


def test_interrupted_placeholders_are_preserved_as_compact_failures(tmp_path: Path):
    """Catches dropping unstarted rows from the denominator or API failure list."""
    document = json.loads((EVIDENCE / "v2-scripted-dev.json").read_text(encoding="utf-8"))
    document.update(mode="live", adapter_kind="provider", model="gpt-5.6-luna", reasoning="none")
    document["status"] = "interrupted"
    document["finished_at"] = None
    pending_id = document["rows"][0]["metered_turn_ids"][0]
    for row in document["rows"]:
        row.update(
            state="unstarted",
            passed=False,
            first_turn_appropriate=False,
            raw_first_turn_appropriate=False,
            final_completed=False,
            error_code=None,
            checks={},
            turns=[],
            metered_turn_ids=[],
            elapsed_ms=0,
            cost_micro_usd=0,
            reserved_micro_usd=0,
            unknown_cost=False,
            input_tokens=0,
            output_tokens=0,
            reasoning_tokens=0,
            calls=[],
        )
    document["rows"][0].update(
        state="in_progress",
        metered_turn_ids=[pending_id],
        cost_micro_usd=None,
        unknown_cost=True,
    )
    document["metered_turn_ids"] = [
        call_id for row in document["rows"] for call_id in row["metered_turn_ids"]
    ]
    path = tmp_path / "interrupted.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    result = read_multiturn_evaluation(path)

    assert result["summary"]["planned"] == 8
    assert result["summary"]["in_progress"] == 1
    assert result["summary"]["unstarted"] == 7
    assert {(item["journey_id"], item["state"]) for item in result["failures"]} >= {
        (document["rows"][0]["journey_id"], "in_progress"),
        (document["rows"][1]["journey_id"], "unstarted"),
    }


def test_reader_rejects_oversize_and_symlink_files(tmp_path: Path):
    """Catches reading an attacker-controlled link or unbounded input."""
    oversized = tmp_path / "large.json"
    oversized.write_bytes(b"x" * 4_000_001)
    with pytest.raises(ValueError):
        read_multiturn_evaluation(oversized)
    target = tmp_path / "target.json"
    target.write_text((EVIDENCE / "v2-scripted-dev.json").read_text(encoding="utf-8"))
    link = tmp_path / "linked.json"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        read_multiturn_evaluation(link)
