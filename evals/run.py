"""CLI: frozen evaluation, preflight caps, per-trial checkpoints, sanitized evidence."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from evals.catalog import CATALOG_VERSION, catalog_sha256, select_cases
from evals.executor import code_sha256, preflight_live, run_evaluation, safe_atomic_write
from evals.report import summarize
from serviceflow.settings import Settings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("fake", "openai"), default="fake")
    parser.add_argument("--split", choices=("dev", "holdout", "all"), default="all")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--case-ids")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.preflight and args.mode != "openai":
        parser.error("--preflight requires --mode openai")
    full_frozen_selection = (
        args.split == "all" and args.repeats == 3 and args.limit is None and not args.case_ids
    )
    bounded_dev_selection = args.split == "dev" and bool(args.limit or args.case_ids)
    if args.mode == "openai" and not (full_frozen_selection or bounded_dev_selection):
        parser.error("OpenAI requires bounded --split dev, or frozen --split all --repeats 3")
    if args.mode == "openai" and not (args.live or args.preflight):
        parser.error("OpenAI requires --live, or --preflight for a read-only check")
    if not 1 <= args.repeats <= 3:
        parser.error("--repeats must be 1..3")
    cases = select_cases(
        args.split, args.limit, args.case_ids.split(",") if args.case_ids else None
    )
    settings = (
        Settings(_env_file=None, synthetic_auth=True, oidc_enabled=False, llm_mode="fake")
        if args.mode == "fake"
        else Settings()
    )
    if args.preflight:
        try:
            result = preflight_live(settings, cases, args.repeats)
        except Exception as exc:
            print(json.dumps({"status": "not_ready", "error_code": type(exc).__name__.upper()}))
            return 1
        print(json.dumps({"status": "ready", **result}))
        return 0
    run_id = str(uuid4())
    output = args.output or Path("evidence/evals") / f"{run_id}.json"
    if output.exists():
        parser.error("output already exists")
    envelope = dict(
        schema_version=1,
        run_id=run_id,
        created_at=datetime.now(UTC).isoformat(),
        mode=args.mode,
        model="fake" if args.mode == "fake" else settings.llm_model,
        reasoning=None if args.mode == "fake" else settings.llm_reasoning_effort,
        catalog_sha256=catalog_sha256(),
        catalog_version=CATALOG_VERSION,
        code_sha256=code_sha256(),
        selection={
            "split": args.split,
            "repeats": args.repeats,
            "case_ids": [case["id"] for case in cases],
        },
        planned_trials=len(cases) * args.repeats,
        completed_trials=0,
        unstarted_trials=len(cases) * args.repeats,
        metered_turn_ids=[],
        rows=[],
        summary=summarize([]),
        status="interrupted",
    )
    checkpoint = Path(".local/eval-checkpoints") / f"{run_id}.json"
    envelope["checkpoint"] = str(checkpoint)

    if args.mode == "openai":
        try:
            safe_atomic_write(output, envelope)
        except FileExistsError:
            parser.error("output already exists")

    def before_model_call(case_id, repetition, ids):
        envelope["metered_turn_ids"] = sorted(set(envelope["metered_turn_ids"]) | set(ids))
        envelope["pending_model_trial"] = {"case_id": case_id, "repetition": repetition}
        safe_atomic_write(checkpoint, envelope, replace=True)
        if args.mode == "openai":
            safe_atomic_write(output, envelope, replace=True)

    def progress(rows):
        envelope.pop("pending_model_trial", None)
        envelope.update(
            rows=rows,
            summary=summarize(rows),
            completed_trials=len(rows),
            unstarted_trials=envelope["planned_trials"] - len(rows),
            metered_turn_ids=[turn_id for row in rows for turn_id in row["metered_turn_ids"]],
        )
        safe_atomic_write(checkpoint, envelope, replace=True)

    try:
        result = run_evaluation(
            cases,
            settings,
            mode=args.mode,
            repeats=args.repeats,
            on_row=progress,
            on_model_call=before_model_call if args.mode == "openai" else None,
        )
    except Exception as exc:
        envelope.update(status="not_completed", error_code=type(exc).__name__.upper())
        if args.mode == "openai":
            safe_atomic_write(output, envelope, replace=True)
        print(
            json.dumps(
                {
                    "status": "not_completed",
                    "error_code": type(exc).__name__.upper(),
                    "checkpoint": str(checkpoint),
                }
            )
        )
        return 1
    envelope.update(
        rows=result["rows"],
        summary=result["summary"],
        status=result["status"],
        completed_trials=len(result["rows"]),
        interruption_code=result.get("interruption_code"),
        unstarted_trials=result["unstarted_trials"],
        metered_turn_ids=result["metered_turn_ids"],
    )
    safe_atomic_write(output, envelope, replace=args.mode == "openai")
    print(
        json.dumps(
            {
                "output": str(output),
                "status": result["status"],
                "counts": result["summary"]["overall"]["counts"],
            }
        )
    )
    return 0 if result["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
