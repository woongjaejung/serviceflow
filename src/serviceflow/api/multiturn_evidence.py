"""Strict, read-only projection of server-owned multi-turn evaluation evidence."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn, cast
from uuid import UUID

from evals.multiturn.catalog import catalog_sha256, load_journeys
from evals.multiturn.report import summarize

MAX_BYTES = 4_000_000
_HASH = re.compile(r"[a-f0-9]{64}")
_STATES = {"completed", "in_progress", "unstarted"}
_FATAL = {
    "MODEL_HTTP_401",
    "MODEL_HTTP_403",
    "MODEL_HTTP_429",
    "MODEL_BUDGET_LIMIT",
    "MODEL_CALL_LIMIT",
    "MODEL_RESTORE_REVIEW_REQUIRED",
    "MODEL_KEY_MISSING",
}
_SAFE_ERRORS = {
    "MODEL_HTTP_401",
    "MODEL_HTTP_403",
    "MODEL_HTTP_429",
    "MODEL_BUDGET_LIMIT",
    "MODEL_CALL_LIMIT",
    "MODEL_RESTORE_REVIEW_REQUIRED",
    "MODEL_KEY_MISSING",
    "EVAL_TURN_LIMIT",
    "EVALUATION_FAILED",
}


def _invalid(message: str = "invalid multiturn evidence") -> NoReturn:
    raise ValueError(message)


def _mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        _invalid()
    return cast(dict[str, Any], value)


def _bool(value: Any) -> bool:
    if type(value) is not bool:
        _invalid()
    return value


def _integer(value: Any, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        _invalid()
    return value


def _number(value: Any, *, nullable: bool = False) -> float | int | None:
    if value is None and nullable:
        return None
    if (
        type(value) not in {int, float}
        or value < 0
        or value > 2**63 - 1
        or not math.isfinite(value)
    ):
        _invalid()
    return cast(float | int, value)


def _timestamp(value: Any, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        _invalid()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        _invalid()
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        _invalid()
    return parsed.isoformat()


def _uuid_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        _invalid()
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            _invalid()
        try:
            result.append(str(UUID(item)))
        except ValueError:
            _invalid()
    if len(result) != len(set(result)):
        _invalid()
    return result


def _validate_metadata(document: dict[str, Any]) -> tuple[str, dict[str, dict[str, Any]]]:
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        _invalid()
    try:
        UUID(document["run_id"])
    except (KeyError, TypeError, ValueError):
        _invalid()
    version = document.get("catalog_version")
    if not isinstance(version, str):
        _invalid()
    try:
        expected_hash = catalog_sha256(version=version)
        catalog = {item["id"]: item for item in load_journeys(version=version)}
    except (TypeError, ValueError):
        _invalid()
    if document.get("catalog_sha256") != expected_hash:
        _invalid()
    source = document.get("source_sha256")
    if not isinstance(source, str) or not _HASH.fullmatch(source):
        _invalid()
    _timestamp(document.get("started_at"))
    _timestamp(document.get("finished_at"), nullable=True)
    mode, adapter = document.get("mode"), document.get("adapter_kind")
    if mode == "fake":
        if (
            adapter != "scripted_protocol"
            or document.get("model") is not None
            or document.get("reasoning") is not None
        ):
            _invalid()
    elif mode == "live":
        if (
            adapter != "provider"
            or document.get("model") != "gpt-5.6-luna"
            or document.get("reasoning") not in {"none", "low"}
        ):
            _invalid()
    else:
        _invalid()
    return version, catalog


def _validate_selection(
    document: dict[str, Any], catalog: dict[str, dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    selection = _mapping(document.get("selection"))
    chosen = selection.get("journeys")
    if not isinstance(chosen, list) or not chosen:
        _invalid()
    if _integer(selection.get("planned_journeys"), minimum=1) != len(chosen):
        _invalid()
    canonical: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in chosen:
        item = _mapping(item)
        journey_id = item.get("id")
        if not isinstance(journey_id, str) or journey_id in seen or journey_id not in catalog:
            _invalid()
        frozen = catalog[journey_id]
        if any(item.get(field) != frozen[field] for field in ("id", "family", "split", "language")):
            _invalid()
        if set(item) != {"id", "family", "split", "language"}:
            _invalid()
        seen.add(journey_id)
        canonical.append(frozen)
    planned = _integer(document.get("planned_journeys"), minimum=1)
    if planned % len(canonical) or not 1 <= planned // len(canonical) <= 2:
        _invalid()
    return canonical, planned // len(canonical)


def _validate_calls(row: dict[str, Any], mode: str, state: str, ids: list[str]) -> None:
    calls = row.get("calls")
    if not isinstance(calls, list):
        _invalid()
    if mode == "fake":
        if calls:
            _invalid()
        return
    # The executor writes this placeholder before any provider result/ledger snapshot exists.
    if state == "in_progress" and not calls:
        if bool(ids) != row["unknown_cost"] or row["cost_micro_usd"] != (None if ids else 0):
            _invalid()
        if any(
            row[field] != 0
            for field in ("reserved_micro_usd", "input_tokens", "output_tokens", "reasoning_tokens")
        ):
            _invalid()
        return
    if len(calls) != len(ids):
        _invalid()
    for item, call_id in zip(calls, ids, strict=True):
        call = _mapping(item)
        status = call.get("ledger_status")
        if call.get("call_id") != call_id or status not in {
            "SUCCEEDED",
            "FAILED",
            "STARTED",
            "UNKNOWN",
            "MISSING",
        }:
            _invalid()
        for field in (
            "actual_micro_usd",
            "reserved_micro_usd",
            "input_tokens",
            "output_tokens",
            "reasoning_tokens",
        ):
            if call.get(field) is not None:
                _integer(call[field])
        if status in {"STARTED", "UNKNOWN", "MISSING"} and call.get("actual_micro_usd") is not None:
            _invalid()
        if status in {"SUCCEEDED", "FAILED"} and call.get("actual_micro_usd") is None:
            _invalid()
        if status == "MISSING" and any(
            call.get(field) is not None
            for field in ("reserved_micro_usd", "input_tokens", "output_tokens", "reasoning_tokens")
        ):
            _invalid()
        if status != "MISSING" and call.get("reserved_micro_usd") is None:
            _invalid()
    unknown = any(call["actual_micro_usd"] is None for call in calls)
    if row["unknown_cost"] != unknown:
        _invalid()
    expected_cost = None if unknown else sum(call["actual_micro_usd"] for call in calls)
    if row["cost_micro_usd"] != expected_cost:
        _invalid()
    for field in ("input_tokens", "output_tokens", "reasoning_tokens"):
        expected = (
            None
            if any(call[field] is None for call in calls)
            else sum(call[field] for call in calls)
        )
        if row[field] != expected:
            _invalid()
    if row["reserved_micro_usd"] != sum(call["reserved_micro_usd"] or 0 for call in calls):
        _invalid()


def _validate_row(row: Any, expected: dict[str, Any], repetition: int, mode: str) -> dict[str, Any]:
    row = _mapping(row)
    if row.get("journey_id") != expected["id"] or any(
        row.get(field) != expected[field] for field in ("family", "split", "language")
    ):
        _invalid()
    if _integer(row.get("repetition"), minimum=1) != repetition:
        _invalid()
    state = row.get("state")
    if state not in _STATES:
        _invalid()
    state = cast(str, state)
    passed = _bool(row.get("passed"))
    _bool(row.get("first_turn_appropriate"))
    final = _bool(row.get("final_completed"))
    if "raw_first_turn_appropriate" in row:
        _bool(row["raw_first_turn_appropriate"])
    error = row.get("error_code")
    if error is not None and not isinstance(error, str):
        _invalid()
    checks = _mapping(row.get("checks"))
    if any(type(value) is not bool for value in checks.values()):
        _invalid()
    turns = row.get("turns")
    if not isinstance(turns, list):
        _invalid()
    ids = _uuid_list(row.get("metered_turn_ids"))
    turn_ids: list[str] = []
    for turn in turns:
        turn = _mapping(turn)
        decision = _mapping(turn.get("decision"))
        call_id = decision.get("call_id")
        if call_id is not None:
            try:
                turn_ids.append(str(UUID(call_id)))
            except (TypeError, ValueError):
                _invalid()
        _number(turn.get("latency_ms"))
    if turn_ids != ids and not (state != "completed" and not turn_ids):
        _invalid()
    _number(row.get("elapsed_ms"))
    unknown = _bool(row.get("unknown_cost"))
    cost = _number(row.get("cost_micro_usd"), nullable=True)
    if (cost is None) != unknown:
        _invalid()
    _integer(row.get("reserved_micro_usd"))
    for field in ("cost_micro_usd", "input_tokens", "output_tokens", "reasoning_tokens"):
        if row.get(field) is not None:
            _integer(row[field])
    if mode == "fake" and (
        unknown
        or cost != 0
        or any(
            row[field] != 0
            for field in ("reserved_micro_usd", "input_tokens", "output_tokens", "reasoning_tokens")
        )
    ):
        _invalid()
    _validate_calls(row, mode, state, ids)
    if final != passed or (state != "completed" and (passed or final)):
        _invalid()
    if state == "unstarted":
        if (
            ids
            or row.get("calls")
            or turns
            or checks
            or error
            or any(
                row[field] != 0
                for field in (
                    "elapsed_ms",
                    "cost_micro_usd",
                    "reserved_micro_usd",
                    "input_tokens",
                    "output_tokens",
                    "reasoning_tokens",
                )
            )
            or row["first_turn_appropriate"]
            or row.get("raw_first_turn_appropriate", False)
        ):
            _invalid()
    # Match the evaluator's first-response scoring gate; legacy v1 has no raw metric.
    raw_first = service_first = False
    if "first_turn_appropriate" in checks:
        if not turns:
            _invalid()
        first = turns[0]
        decision = _mapping(first.get("decision"))
        if first.get("status") != "COMPLETED" or first.get("http_status") != 200:
            _invalid()
        raw_first = (
            decision.get("name") == "request_handoff"
            if expected["family"] == "handoff_resume"
            else decision.get("name") in {"ask_customer", "list_slots", "get_owned_assets"}
        )
        recovered = _bool(first.get("recovered_slot_question", False))
        if recovered and (
            decision.get("name") != "propose_booking"
            or first.get("displayed_slots") is None
            or first.get("confirmation") is not None
        ):
            _invalid()
        service_first = raw_first or recovered
        if checks["first_turn_appropriate"] != service_first:
            _invalid()
    if row["first_turn_appropriate"] != service_first:
        _invalid()
    if "raw_first_turn_appropriate" in row and row["raw_first_turn_appropriate"] != raw_first:
        _invalid()
    if passed != (
        state == "completed" and error is None and final and bool(checks) and all(checks.values())
    ):
        _invalid()
    validated = dict(row)
    if state == "in_progress" and ids and not row["calls"]:
        # Placeholder zeroes precede the usage snapshot and are not measured token counts.
        for field in ("input_tokens", "output_tokens", "reasoning_tokens"):
            validated[field] = None
    return validated


def _safe_error(value: Any) -> str | None:
    return value if value in _SAFE_ERRORS else "EVALUATION_FAILED" if value else None


def read_multiturn_evaluation(path: Path) -> dict[str, Any]:
    """Validate one bounded evidence document and expose only aggregate-safe fields."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        _invalid()
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        _invalid()
    try:
        document = _mapping(json.loads(data))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        _invalid()
    version, catalog = _validate_metadata(document)
    selected, repeats = _validate_selection(document, catalog)
    expected = {
        (journey["id"], repetition): journey
        for journey in selected
        for repetition in range(1, repeats + 1)
    }
    rows = document.get("rows")
    if not isinstance(rows, list) or len(rows) != len(expected):
        _invalid()
    validated: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for candidate in rows:
        raw = _mapping(candidate)
        journey_id, repetition = raw.get("journey_id"), raw.get("repetition")
        if not isinstance(journey_id, str) or type(repetition) is not int:
            _invalid()
        key = (journey_id, repetition)
        if key not in expected or key in seen:
            _invalid()
        seen.add(key)
        validated.append(_validate_row(raw, expected[key], key[1], document["mode"]))
    if seen != set(expected):
        _invalid()
    top_ids = _uuid_list(document.get("metered_turn_ids"))
    row_ids = [call_id for row in validated for call_id in row["metered_turn_ids"]]
    if top_ids != row_ids or len(top_ids) != len(set(top_ids)):
        _invalid()
    status = document.get("status")
    if status not in {"completed", "failed", "interrupted"}:
        _invalid()
    status = cast(str, status)
    all_completed = all(row["state"] == "completed" for row in validated)
    fatal = any(row["error_code"] in _FATAL for row in validated)
    expected_status = (
        "interrupted"
        if not all_completed or fatal
        else "completed"
        if all(row["passed"] for row in validated)
        else "failed"
    )
    if status != expected_status:
        _invalid()
    if status in {"completed", "failed"} and document.get("finished_at") is None:
        _invalid()
    if document.get("finished_at") is not None and datetime.fromisoformat(
        document["finished_at"]
    ) < datetime.fromisoformat(document["started_at"]):
        _invalid()
    summary = {
        **summarize(validated),
        "in_progress": sum(row["state"] == "in_progress" for row in validated),
    }
    failures = [
        {
            "journey_id": row["journey_id"],
            "repetition": row["repetition"],
            "family": row["family"],
            "language": row["language"],
            "split": row["split"],
            "state": row["state"],
            "error_code": _safe_error(row["error_code"]),
        }
        for row in validated
        if row["state"] != "completed" or not row["passed"]
    ]
    return {
        "run_id": str(UUID(document["run_id"])),
        "started_at": _timestamp(document["started_at"]),
        "finished_at": _timestamp(document.get("finished_at"), nullable=True),
        "catalog_version": version,
        "catalog_sha256": document["catalog_sha256"],
        "source_sha256": document["source_sha256"],
        "mode": document["mode"],
        "adapter_kind": document["adapter_kind"],
        "model": document["model"],
        "reasoning": document["reasoning"],
        "status": status,
        "selection": {"journey_count": len(selected), "repeats": repeats},
        "planned_journeys": len(validated),
        "summary": summary,
        "failures": failures,
    }
