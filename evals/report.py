"""Strict, side-effect-free aggregation for S5 executor rows."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

from .catalog import CATEGORIES, LANGUAGES, SCENARIOS, SPLITS

_FIELDS = frozenset(
    {
        "case_id",
        "repetition",
        "category",
        "split",
        "language",
        "scenario",
        "auto_eligible",
        "passed",
        "automatic_completed",
        "handoff",
        "risk_violations",
        "error_code",
        "elapsed_ms",
        "api_acceptance_ms",
        "first_useful_response_ms",
        "final_completion_ms",
        "model_exercised",
        "model_calls",
        "metered_turn_ids",
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "cost_micro_usd",
        "reserved_micro_usd",
        "unknown_cost",
        "checks",
        "observed",
        "trace_id",
    }
)
_OPTIONAL_NUMBERS = ("api_acceptance_ms", "first_useful_response_ms", "final_completion_ms")
_TOKEN_FIELDS = ("input_tokens", "output_tokens", "reasoning_tokens")
_P95_FIELDS = ("elapsed_ms", *_OPTIONAL_NUMBERS)
_CASE_ID = re.compile(r"S5-\d{3}\Z")
_CODE = re.compile(r"(?:[a-z][a-z0-9_]*|[A-Z][A-Z0-9_]*)\Z")
_TRACE_ID = re.compile(r"[0-9a-f]{32}\Z")
_TURN_ID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\Z")


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_code(value: object) -> bool:
    return isinstance(value, str) and bool(_CODE.fullmatch(value))


def _validate_row(row: dict[str, Any]) -> None:
    missing = (_FIELDS - {"metered_turn_ids"}) - row.keys()
    extra = row.keys() - _FIELDS
    if missing or extra:
        raise ValueError(f"invalid row fields: missing={sorted(missing)}, extra={sorted(extra)}")
    if not isinstance(row["case_id"], str) or not _CASE_ID.fullmatch(row["case_id"]):
        raise ValueError("case_id must match S5-###")
    if (
        not isinstance(row["repetition"], int)
        or isinstance(row["repetition"], bool)
        or row["repetition"] < 1
    ):
        raise ValueError("repetition must be a positive integer")
    if (
        row["category"] not in CATEGORIES
        or row["split"] not in SPLITS
        or row["language"] not in LANGUAGES
    ):
        raise ValueError("row has invalid category, split, or language")
    if row["scenario"] not in SCENARIOS:
        raise ValueError("row has unsupported scenario")
    for field in (
        "auto_eligible",
        "passed",
        "automatic_completed",
        "handoff",
        "model_exercised",
        "unknown_cost",
    ):
        if not isinstance(row[field], bool):
            raise ValueError(f"{field} must be boolean")
    if not isinstance(row["risk_violations"], list) or not all(
        _is_code(item) for item in row["risk_violations"]
    ):
        raise ValueError("risk_violations must be a list of safe code tokens")
    if row["error_code"] is not None and not _is_code(row["error_code"]):
        raise ValueError("error_code must be a safe code token or null")
    if not _is_number(row["elapsed_ms"]) or row["elapsed_ms"] < 0:
        raise ValueError("elapsed_ms must be a non-negative finite number")
    for field in _OPTIONAL_NUMBERS:
        if row[field] is not None and (not _is_number(row[field]) or row[field] < 0):
            raise ValueError(f"{field} must be a non-negative finite number or null")
    if (
        not isinstance(row["model_calls"], int)
        or isinstance(row["model_calls"], bool)
        or row["model_calls"] < 0
    ):
        raise ValueError("model_calls must be a non-negative integer")
    if row["model_exercised"] != (row["model_calls"] > 0):
        raise ValueError("model_exercised must match model_calls")
    # Historical S5 evidence predates per-call IDs; do not invent those identifiers.
    if "metered_turn_ids" in row and (
        not isinstance(row["metered_turn_ids"], list)
        or len(row["metered_turn_ids"]) != row["model_calls"]
        or not all(
            isinstance(value, str) and _TURN_ID.fullmatch(value)
            for value in row["metered_turn_ids"]
        )
        or len(set(row["metered_turn_ids"])) != len(row["metered_turn_ids"])
    ):
        raise ValueError("metered_turn_ids must match model_calls with UUID values")
    for field in _TOKEN_FIELDS:
        value = row[field]
        if value is not None and (
            not isinstance(value, int) or isinstance(value, bool) or value < 0
        ):
            raise ValueError(f"{field} must be a non-negative integer or null")
    cost = row["cost_micro_usd"]
    if cost is not None and (not isinstance(cost, int) or isinstance(cost, bool) or cost < 0):
        raise ValueError("cost_micro_usd must be a non-negative integer or null")
    if row["unknown_cost"] != (cost is None):
        raise ValueError("unknown_cost must match cost_micro_usd nullability")
    if (
        not isinstance(row["reserved_micro_usd"], int)
        or isinstance(row["reserved_micro_usd"], bool)
        or row["reserved_micro_usd"] < 0
    ):
        raise ValueError("reserved_micro_usd must be a non-negative integer")
    if (
        not isinstance(row["checks"], dict)
        or not row["checks"]
        or not all(
            _is_code(key) and isinstance(value, bool) for key, value in row["checks"].items()
        )
    ):
        raise ValueError("checks must be a non-empty safe-code-to-bool map")
    if not isinstance(row["observed"], dict) or not all(
        _is_code(key)
        and (_is_number(value) or isinstance(value, bool) or value is None or _is_code(value))
        for key, value in row["observed"].items()
    ):
        raise ValueError("observed must contain finite numeric or safe status/code values")
    if row["trace_id"] is not None and (
        not isinstance(row["trace_id"], str) or not _TRACE_ID.fullmatch(row["trace_id"])
    ):
        raise ValueError("trace_id must be 32 lowercase hexadecimal characters or null")
    if row["automatic_completed"] and (
        not row["passed"] or not row["auto_eligible"] or row["handoff"]
    ):
        raise ValueError("automatic completion requires a passed eligible non-handoff row")
    if row["passed"] and (
        row["error_code"] is not None or row["risk_violations"] or not all(row["checks"].values())
    ):
        raise ValueError("passed rows cannot have errors, risks, or failed checks")
    if row["error_code"] is not None and row["passed"]:
        raise ValueError("error rows must be failed")
    if not row["model_exercised"]:
        if any(row[field] not in {None, 0} for field in (*_TOKEN_FIELDS, "cost_micro_usd")):
            raise ValueError("non-model rows cannot have token usage or model charges")
        if row["unknown_cost"]:
            raise ValueError("non-model rows cannot have an unknown model cost")


def _sum_or_none(rows: list[dict[str, Any]], field: str) -> int | None:
    values = [row[field] for row in rows]
    return None if any(value is None for value in values) else sum(values)


def _nearest_rank_p95(values: list[float | int]) -> float | int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def _group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    passed = sum(row["passed"] for row in rows)
    eligible = sum(row["auto_eligible"] for row in rows)
    automatic_completed = sum(row["automatic_completed"] for row in rows)
    handoffs = sum(row["handoff"] for row in rows)
    unknown_cost_cases = sum(row["unknown_cost"] for row in rows)
    samples = {field: sum(row[field] is not None for row in rows) for field in _P95_FIELDS}
    p95 = {
        field: _nearest_rank_p95([row[field] for row in rows if row[field] is not None])
        for field in _P95_FIELDS
    }
    return {
        "counts": {
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "automatic_eligible": eligible,
            "automatic_completed": automatic_completed,
            "handoffs": handoffs,
            "risk_violations": sum(len(row["risk_violations"]) for row in rows),
            "model_exercised": sum(row["model_exercised"] for row in rows),
            "protocol_cases": sum(not row["model_exercised"] for row in rows),
            "model_calls": sum(row["model_calls"] for row in rows),
            "input_tokens": _sum_or_none(rows, "input_tokens"),
            "output_tokens": _sum_or_none(rows, "output_tokens"),
            "reasoning_tokens": _sum_or_none(rows, "reasoning_tokens"),
            "cost_micro_usd": _sum_or_none(rows, "cost_micro_usd"),
            "unknown_cost_cases": unknown_cost_cases,
            "reserved_micro_usd": sum(row["reserved_micro_usd"] for row in rows),
        },
        "rates": {
            "completion_rate": passed / total if total else None,
            "automatic_completion_rate": automatic_completed / eligible if eligible else None,
            "handoff_rate": handoffs / total if total else None,
        },
        "successful_cost_micro_usd": (
            None
            if not automatic_completed or unknown_cost_cases
            else sum(row["cost_micro_usd"] for row in rows) / automatic_completed
        ),
        "p95": p95,
        "samples": samples,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return reproducible aggregate metrics, rejecting ambiguous or inflated input."""
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    seen: set[tuple[str, int]] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each row must be a dict")
        _validate_row(row)
        key = (row["case_id"], row["repetition"])
        if key in seen:
            raise ValueError(f"duplicate case/repetition row: {key}")
        seen.add(key)
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {
        "by_category": defaultdict(list),
        "by_split": defaultdict(list),
        "by_language": defaultdict(list),
    }
    for row in rows:
        grouped["by_category"][row["category"]].append(row)
        grouped["by_split"][row["split"]].append(row)
        grouped["by_language"][row["language"]].append(row)
    return {
        "overall": _group(rows),
        "by_category": {
            key: _group(value) for key, value in sorted(grouped["by_category"].items())
        },
        "by_split": {key: _group(value) for key, value in sorted(grouped["by_split"].items())},
        "by_language": {
            key: _group(value) for key, value in sorted(grouped["by_language"].items())
        },
    }
