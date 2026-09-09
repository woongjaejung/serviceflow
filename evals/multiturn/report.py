"""Separate first-response suitability, terminal completion and actual model cost."""

from __future__ import annotations

import math
from typing import Any


def _metrics(rows: list[dict]) -> dict:
    started = [r for r in rows if r["state"] != "unstarted"]
    done = [r for r in rows if r["state"] == "completed"]
    latencies = sorted(t["latency_ms"] for r in rows for t in r["turns"])
    return {
        "planned": len(rows),
        "started": len(started),
        "completed": len(done),
        "passed": sum(r["passed"] for r in rows),
        "failed": sum(not r["passed"] for r in done),
        "unstarted": len(rows) - len(started),
        "first_turn_appropriate": sum(r["first_turn_appropriate"] for r in rows),
        **(
            {
                "raw_first_turn_appropriate": sum(
                    r.get("raw_first_turn_appropriate", r["first_turn_appropriate"]) for r in rows
                )
            }
            if any("raw_first_turn_appropriate" in r for r in rows)
            else {}
        ),
        "final_completed": sum(r["final_completed"] for r in rows),
        "completion_rate": sum(r["final_completed"] for r in rows) / len(rows) if rows else 0,
        "model_calls": sum(len(r["metered_turn_ids"]) for r in rows),
        "turn_latency_p95_ms": latencies[math.ceil(len(latencies) * 0.95) - 1]
        if latencies
        else None,
        "unknown_cost": any(r["unknown_cost"] for r in rows),
        **{
            field: None if any(r[field] is None for r in rows) else sum(r[field] for r in rows)
            for field in ("cost_micro_usd", "input_tokens", "output_tokens", "reasoning_tokens")
        },
        "reserved_micro_usd": sum(r["reserved_micro_usd"] for r in rows),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    keys = [(r["journey_id"], r["repetition"]) for r in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate journey/repetition")
    return {
        **_metrics(rows),
        **{
            f"by_{field}": {
                value: _metrics([r for r in rows if r[field] == value])
                for value in sorted({r[field] for r in rows})
            }
            for field in ("family", "language", "split")
        },
    }
