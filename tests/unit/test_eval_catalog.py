import hashlib
import json
from pathlib import Path

import pytest

from evals.catalog import CATALOG_VERSION, catalog_sha256, load_cases, select_cases


def test_frozen_catalog_has_required_balanced_population() -> None:
    cases = load_cases()
    assert len(cases) == 120
    assert sum(case["split"] == "dev" for case in cases) == 80
    assert sum(case["comparison"] for case in cases) == 60
    assert {case["category"] for case in cases} == {
        "booking",
        "replacement",
        "policy",
        "confirmation",
        "recovery",
        "conversation",
    }
    for category in {case["category"] for case in cases}:
        category_cases = [case for case in cases if case["category"] == category]
        assert len(category_cases) == 20
        assert sum(case["language"] == "ko" for case in category_cases) == 10
        assert sum(case["language"] == "en" for case in category_cases) == 10


def test_selection_is_stable_and_rejects_unknown_or_duplicate_ids() -> None:
    selected = select_cases(split="dev", case_ids=["S5-002", "S5-001"])
    assert [case["id"] for case in selected] == ["S5-002", "S5-001"]
    assert len(select_cases(split="holdout")) == 40
    with pytest.raises(ValueError, match="unknown"):
        select_cases(case_ids=["S5-999"])
    with pytest.raises(ValueError, match="duplicates"):
        select_cases(case_ids=["S5-001", "S5-001"])


def test_lock_detects_any_catalog_byte_drift(tmp_path: Path) -> None:
    cases_dir = tmp_path / "evals" / "cases"
    cases_dir.mkdir(parents=True)
    source = Path(__file__).parents[2] / "evals" / "cases"
    raw = (source / "catalog.json").read_bytes()
    (cases_dir / "catalog.json").write_bytes(raw)
    (cases_dir / "lock.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "catalog_version": CATALOG_VERSION,
                "catalog_sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    )
    assert catalog_sha256(tmp_path) == hashlib.sha256(raw).hexdigest()
    (cases_dir / "catalog.json").write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="drift"):
        load_cases(tmp_path)


def test_questions_are_not_automatic_mutation_targets() -> None:
    for case in load_cases():
        if case["scenario"].startswith("clarify_"):
            assert case["auto_eligible"] is False


def test_editing_catalog_and_lock_cannot_silently_relock(tmp_path):
    cases = load_cases()
    cases[-1]["prompt"] = "Changed after freeze"
    raw = (json.dumps(cases, ensure_ascii=False, indent=2) + "\n").encode()
    (tmp_path / "catalog.json").write_bytes(raw)
    (tmp_path / "lock.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "catalog_version": CATALOG_VERSION,
                "catalog_sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    )
    with pytest.raises(ValueError, match="drift"):
        load_cases(tmp_path)
