"""Read-only staff operations and validated, explicitly synthetic benchmark summaries."""

import json
import re
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func, select

from evals.catalog import CATALOG_VERSION, catalog_sha256, load_cases
from evals.report import summarize
from serviceflow.api.auth import CurrentStaff, DatabaseSession
from serviceflow.api.multiturn_evidence import read_multiturn_evaluation
from serviceflow.db.handoff_models import HandoffCase
from serviceflow.db.models import Action, OutboxJob

router = APIRouter(prefix="/api/ops", tags=["staff operations"])
MAX_BYTES = 4_000_000


def read_evaluation(path: Path) -> dict[str, Any]:
    """Reject incomplete/tampered manifests and recompute aggregates from every raw trial."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("invalid evidence file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("evidence too large")
    document = json.loads(data)
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise ValueError("invalid schema")
    run_id = str(UUID(document["run_id"]))
    if (
        path.stem != run_id
        or document["catalog_sha256"] != catalog_sha256()
        or document.get("catalog_version") != CATALOG_VERSION
    ):
        raise ValueError("manifest mismatch")
    if not re.fullmatch(r"[a-f0-9]{64}", document["code_sha256"]):
        raise ValueError("invalid code hash")
    created = datetime.fromisoformat(document["created_at"])
    if created.tzinfo is None:
        raise ValueError("missing timestamp zone")
    mode = document["mode"]
    valid = (mode == "fake" and document["model"] == "fake" and document["reasoning"] is None) or (
        mode == "openai"
        and document["model"] == "gpt-5.6-luna"
        and document["reasoning"] in {"none", "low"}
    )
    if not valid:
        raise ValueError("inconsistent model metadata")
    if document["status"] not in {"completed", "failed", "interrupted"}:
        raise ValueError("invalid status")
    selection = document["selection"]
    repeats, ids = selection["repeats"], selection["case_ids"]
    if type(repeats) is not int or not 1 <= repeats <= 3 or not isinstance(ids, list):
        raise ValueError("invalid selection")
    catalog = {case["id"]: case for case in load_cases()}
    if not ids or len(ids) != len(set(ids)) or any(item not in catalog for item in ids):
        raise ValueError("invalid cases")
    if selection["split"] not in {"all", "dev", "holdout"} or any(
        selection["split"] != "all" and catalog[item]["split"] != selection["split"] for item in ids
    ):
        raise ValueError("invalid split")
    expected = {(item, repeat) for item in ids for repeat in range(1, repeats + 1)}
    rows = document["rows"]
    if not isinstance(rows, list) or document["planned_trials"] != len(expected):
        raise ValueError("trial count mismatch")
    actual = {(row["case_id"], row["repetition"]) for row in rows}
    if actual != expected and document["status"] != "interrupted":
        raise ValueError("missing trials")
    if not actual <= expected:
        raise ValueError("unexpected trials")
    for row in rows:
        if mode == "fake" and (
            row["unknown_cost"]
            or any(
                row[field] != 0
                for field in (
                    "cost_micro_usd",
                    "reserved_micro_usd",
                    "input_tokens",
                    "output_tokens",
                    "reasoning_tokens",
                )
            )
        ):
            raise ValueError("fake run has provider usage")
        case = catalog[row["case_id"]]
        for field in ("category", "split", "language", "scenario", "auto_eligible"):
            if row[field] != case[field]:
                raise ValueError("case metadata mismatch")
    summary = summarize(rows)
    if document["status"] == "completed" and summary["overall"]["counts"]["failed"]:
        raise ValueError("failed trials marked completed")
    return {
        "run_id": run_id,
        "created_at": created.isoformat(),
        "mode": document["mode"],
        "model": document["model"],
        "reasoning": document["reasoning"],
        "catalog_sha256": document["catalog_sha256"],
        "catalog_version": CATALOG_VERSION,
        "code_sha256": document["code_sha256"],
        "selection": {"split": selection["split"], "repeats": repeats, "case_ids": ids},
        "planned_trials": len(expected),
        "observed_trials": len(rows),
        "status": document["status"],
        "summary": summary,
        "scope": "shared_synthetic_benchmark",
    }


@router.get("/overview")
def overview(session: DatabaseSession, staff: CurrentStaff, request: Request) -> dict[str, Any]:
    def counts(model: Any) -> dict[str, int]:
        return {
            status: count
            for status, count in session.execute(
                select(model.status, func.count())
                .where(model.tenant_id == staff.tenant_id)
                .group_by(model.status)
            ).all()
        }

    return {
        "controls": request.app.state.controls.snapshot(),
        "scope": "own_tenant",
        "tenant_id": str(staff.tenant_id),
        "actions": counts(Action),
        "outbox": counts(OutboxJob),
        "handoffs": counts(HandoffCase),
    }


@router.get("/evaluations")
def evaluations(staff: CurrentStaff, request: Request) -> dict[str, Any]:
    del staff
    root = Path(request.app.state.settings.evaluation_directory)
    runs, invalid = [], 0
    for path in sorted(root.glob("*.json"), reverse=True)[:100]:
        try:
            runs.append(read_evaluation(path))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            invalid += 1
    runs.sort(key=lambda item: item["created_at"], reverse=True)
    return {"scope": "shared_synthetic_benchmark", "runs": runs, "invalid_files": invalid}


@router.get("/multiturn-evaluations")
def multiturn_evaluations(staff: CurrentStaff, request: Request) -> dict[str, Any]:
    """List only validated aggregate data from server-owned multi-turn evidence."""
    del staff
    root = Path(request.app.state.settings.multiturn_evaluation_directory)
    try:
        paths = list(islice((path for path in root.iterdir() if path.suffix == ".json"), 101))
    except OSError:
        raise HTTPException(
            503,
            {"code": "EVIDENCE_DIRECTORY_UNAVAILABLE", "message": "평가 폴더를 읽을 수 없습니다."},
        ) from None
    if len(paths) > 100:
        raise HTTPException(
            503,
            {
                "code": "EVIDENCE_LIMIT",
                "message": "평가 파일이100개를 초과했습니다. 조회할 폴더를 나누어 주세요.",
            },
        )
    runs, invalid = [], 0
    for path in paths:
        try:
            runs.append(read_multiturn_evaluation(path))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            invalid += 1
    duplicates = {
        item["run_id"]
        for item in runs
        if sum(other["run_id"] == item["run_id"] for other in runs) > 1
    }
    if duplicates:
        invalid += sum(item["run_id"] in duplicates for item in runs)
        runs = [item for item in runs if item["run_id"] not in duplicates]
    runs.sort(key=lambda item: datetime.fromisoformat(item["started_at"]), reverse=True)
    return {"scope": "shared_synthetic_multiturn_benchmark", "runs": runs, "invalid_files": invalid}


@router.get("/evaluations/{run_id}")
def evaluation(run_id: UUID, staff: CurrentStaff, request: Request) -> dict[str, Any]:
    del staff
    path = Path(request.app.state.settings.evaluation_directory) / f"{run_id}.json"
    try:
        return read_evaluation(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(
            404, {"code": "EVIDENCE_UNAVAILABLE", "message": "검증된 평가 자료가 없습니다."}
        ) from None
