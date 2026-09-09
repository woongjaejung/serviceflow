"""Opt-in 12-request regression probe for missing booking time and product lookup."""

import argparse
import asyncio
import json
from pathlib import Path

from sqlalchemy import text

from ops import live_load_test as harness
from serviceflow.db.session import build_engine
from serviceflow.settings import Settings

SCENARIOS = (
    ("missing_time_original", "내 제품 수리를 예약하고 싶어요.", "ask_customer"),
    ("missing_time_english", "I would like to book a repair for my appliance.", "ask_customer"),
    ("products_readonly", "내 제품을 보여 주세요", "get_owned_assets"),
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    settings = Settings()
    if settings.llm_mode != "openai":
        parser.error("probe requires configured openai mode")
    preflight = harness._preflight(settings, 12, args.output)
    if not args.live:
        print(json.dumps(preflight, indent=2))
        return 0 if harness._preflight_ok(preflight) else 1
    if not harness._preflight_ok(preflight):
        parser.error("probe preflight refused before any provider call")
    engine = build_engine(settings)
    old_scenarios = harness.SCENARIOS
    try:
        with engine.connect() as lock:
            if not lock.execute(
                text("select pg_try_advisory_lock(:key)"), {"key": harness._LOCK_KEY}
            ).scalar_one():
                parser.error("another live batch holds the budget lock")
            try:
                harness.SCENARIOS = SCENARIOS
                report = asyncio.run(
                    harness.run_with_adapter(settings, engine, None, 12, 3, args.output)
                )
            finally:
                lock.execute(text("select pg_advisory_unlock(:key)"), {"key": harness._LOCK_KEY})
        print(json.dumps({"output": str(args.output), "passed": report["acceptance_passed"]}))
        return 0 if report["acceptance_passed"] else 1
    finally:
        harness.SCENARIOS = old_scenarios
        engine.dispose()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        raise SystemExit(f"Probe stopped: {type(exc).__name__}; inspect its report") from None
