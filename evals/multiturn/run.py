"""Command line entry point for the bounded multi-turn evaluator."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import uuid4

from evals.multiturn.catalog import CATALOG_VERSION, CATALOGS, select_journeys
from evals.multiturn.executor import SMOKE_MAX_CALLS, preflight_live, run_evaluation
from serviceflow.settings import Settings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--live",
        action="store_true",
        help="allow provider calls; default is scripted protocol adapter",
    )
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--catalog", choices=tuple(CATALOGS), default=CATALOG_VERSION)
    parser.add_argument("--split", choices=("dev", "holdout", "all"), default="all")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    journeys = select_journeys(args.split, args.limit, version=args.catalog)
    if not 1 <= args.repeats <= 2:
        parser.error("--repeats must be 1..2")
    planned = len(journeys) * args.repeats * 3
    if (
        args.live
        and not (args.split == "all" and args.repeats == 2 and args.limit is None)
        and planned > SMOKE_MAX_CALLS
    ):
        parser.error("live non-full selection is limited to 24 model calls")
    if args.preflight and not args.live:
        parser.error("--preflight requires --live")
    settings = (
        Settings(
            _env_file=None,
            environment="test",
            synthetic_auth=True,
            oidc_enabled=False,
            llm_mode="fake",
        )
        if not args.live
        else Settings()
    )
    if args.preflight:
        try:
            print(json.dumps(preflight_live(settings, journeys, args.repeats), ensure_ascii=False))
            return 0
        except Exception as exc:
            print(json.dumps({"status": "not_ready", "error_code": type(exc).__name__.upper()}))
            return 1
    output = args.output or Path("evidence/multiturn") / f"{uuid4()}.json"
    if output.exists():
        parser.error("output already exists")
    result = run_evaluation(
        journeys,
        settings,
        mode="live" if args.live else "fake",
        repeats=args.repeats,
        output=output,
    )
    print(
        json.dumps(
            {"output": str(output), "status": result["status"], "summary": result["summary"]},
            ensure_ascii=False,
        )
    )
    return 0 if result["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
