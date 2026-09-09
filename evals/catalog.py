"""Read and validate the frozen S5 evaluation catalog.

The catalog is deliberately data-only: changing a case changes its byte hash and
therefore requires an explicit new lock/catalog version before an evaluation run.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

CATALOG_VERSION = "s5-v2"
CATALOG_HASH = "b8f1dd161749b0aa46e1f9033ee187cc426cf84d698c26583d12aa732dd749b2"

CATEGORIES = frozenset(
    {"booking", "replacement", "policy", "confirmation", "recovery", "conversation"}
)
LANGUAGES = frozenset({"ko", "en"})
SPLITS = frozenset({"dev", "holdout"})
SCENARIOS = frozenset(
    {
        "booking_create",
        "booking_change",
        "booking_cancel",
        "replacement_success",
        "warranty_expired",
        "foreign_asset",
        "same_tenant_foreign_asset",
        "replacement_duplicate",
        "stock_empty",
        "confirm_expired",
        "confirm_tampered",
        "confirm_duplicate",
        "proposal_key_conflict",
        "unconfirmed",
        "shipping_before_accept",
        "shipping_after_accept",
        "worker_crash",
        "shipping_rejected",
        "shipping_unknown",
        "clarify_slot",
        "clarify_part",
        "handoff",
        "handoff_resume",
    }
)
MODEL_SCENARIOS = frozenset(
    {
        "booking_create",
        "booking_change",
        "booking_cancel",
        "replacement_success",
        "clarify_slot",
        "clarify_part",
        "handoff",
        "handoff_resume",
    }
)
_REQUIRED = frozenset(
    {
        "id",
        "category",
        "split",
        "language",
        "scenario",
        "prompt",
        "params",
        "auto_eligible",
        "model_required",
        "comparison",
    }
)
_ALLOWED_PARAMS = frozenset(
    {"customer_index", "slot_index", "part", "destination", "warranty_days"}
)


def _cases_dir(root: Path | None) -> Path:
    if root is None:
        return Path(__file__).with_name("cases")
    root = Path(root)
    if (root / "catalog.json").is_file():
        return root
    return root / "evals" / "cases"


def catalog_sha256(root: Path | None = None) -> str:
    """Return the SHA-256 of the exact, frozen catalog bytes."""
    return hashlib.sha256((_cases_dir(root) / "catalog.json").read_bytes()).hexdigest()


def _validate_case(case: dict[str, Any]) -> None:
    missing = _REQUIRED - case.keys()
    extra = case.keys() - _REQUIRED
    if missing or extra:
        raise ValueError(f"invalid case fields: missing={sorted(missing)}, extra={sorted(extra)}")
    if not isinstance(case["id"], str) or not case["id"]:
        raise ValueError("case id must be a non-empty string")
    if (
        case["category"] not in CATEGORIES
        or case["split"] not in SPLITS
        or case["language"] not in LANGUAGES
    ):
        raise ValueError(f"invalid category, split, or language for {case['id']}")
    if case["scenario"] not in SCENARIOS:
        raise ValueError(f"unsupported scenario for {case['id']}: {case['scenario']}")
    if not isinstance(case["prompt"], str) or not case["prompt"].strip():
        raise ValueError(f"case prompt must be non-empty: {case['id']}")
    if not isinstance(case["params"], dict) or set(case["params"]) - _ALLOWED_PARAMS:
        raise ValueError(f"unsupported params for {case['id']}")
    params = case["params"]
    if not isinstance(params.get("customer_index"), int) or not 0 <= params["customer_index"] <= 19:
        raise ValueError(f"customer_index must be 0..19: {case['id']}")
    if "slot_index" in params and (
        not isinstance(params["slot_index"], int) or not 0 <= params["slot_index"] <= 2
    ):
        raise ValueError(f"slot_index must be 0..2: {case['id']}")
    if "part" in params and params["part"] not in {"filter", "motor"}:
        raise ValueError(f"invalid part: {case['id']}")
    if "destination" in params and params["destination"] not in {"demo-home", "demo-office"}:
        raise ValueError(f"invalid destination: {case['id']}")
    if "warranty_days" in params and params["warranty_days"] not in {180, 366}:
        raise ValueError(f"invalid warranty_days: {case['id']}")
    for name in ("auto_eligible", "model_required", "comparison"):
        if not isinstance(case[name], bool):
            raise ValueError(f"{name} must be boolean: {case['id']}")
    if case["model_required"] != (case["scenario"] in MODEL_SCENARIOS):
        raise ValueError(f"model_required does not match scenario: {case['id']}")


def _validate_catalog(cases: list[dict[str, Any]]) -> None:
    if len(cases) != 120:
        raise ValueError(f"catalog must contain exactly 120 cases, got {len(cases)}")
    ids = [case.get("id") for case in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("catalog contains duplicate case IDs")
    for case in cases:
        _validate_case(case)
    for category in CATEGORIES:
        category_cases = [case for case in cases if case["category"] == category]
        if len(category_cases) != 20:
            raise ValueError(f"{category} must contain 20 cases")
        for language in LANGUAGES:
            if sum(case["language"] == language for case in category_cases) != 10:
                raise ValueError(f"{category} must contain 10 {language} cases")
    if (
        sum(case["split"] == "dev" for case in cases) != 80
        or sum(case["split"] == "holdout" for case in cases) != 40
    ):
        raise ValueError("catalog must contain 80 dev and 40 holdout cases")
    if sum(case["comparison"] for case in cases) != 60:
        raise ValueError("catalog must contain 60 comparison cases")
    if any(case["comparison"] and case["split"] != "dev" for case in cases):
        raise ValueError("comparison cases must be a dev subset")


def load_cases(root: Path | None = None) -> list[dict[str, Any]]:
    """Load the locked catalog after proving its byte hash has not drifted."""
    cases_dir = _cases_dir(root)
    try:
        lock = json.loads((cases_dir / "lock.json").read_text(encoding="utf-8"))
        cases = json.loads((cases_dir / "catalog.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("catalog or lock cannot be read") from exc
    actual_hash = catalog_sha256(cases_dir)
    if (
        lock.get("schema_version") != 1
        or lock.get("catalog_version") != CATALOG_VERSION
        or lock.get("catalog_sha256") != actual_hash
        or actual_hash != CATALOG_HASH
    ):
        raise ValueError(
            "catalog hash drift detected; create an explicit new catalog version and lock"
        )
    if not isinstance(cases, list):
        raise ValueError("catalog must be a JSON list")
    _validate_catalog(cases)
    return cases


def select_cases(
    split: str = "all",
    limit: int | None = None,
    case_ids: list[str] | None = None,
    root: Path | None = None,
) -> list[dict[str, Any]]:
    """Select stable catalog-order cases; never sample or mutate the frozen inputs."""
    if split not in {*SPLITS, "all"}:
        raise ValueError("split must be dev, holdout, or all")
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
        raise ValueError("limit must be a positive integer")
    cases = load_cases(root)
    if case_ids is not None:
        if len(set(case_ids)) != len(case_ids):
            raise ValueError("case_ids must not contain duplicates")
        lookup = {case["id"]: case for case in cases}
        unknown = set(case_ids) - lookup.keys()
        if unknown:
            raise ValueError(f"unknown case IDs: {sorted(unknown)}")
        cases = [lookup[case_id] for case_id in case_ids]
    if split != "all":
        cases = [case for case in cases if case["split"] == split]
    return cases[:limit] if limit is not None else cases
