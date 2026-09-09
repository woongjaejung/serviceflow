import asyncio
import json

import pytest

from ops.load_test import run_load


@pytest.mark.integration
def test_short_harness_uses_actual_http_and_keeps_fake_budget_unchanged(tmp_path):
    report_path = tmp_path / "load.json"
    report = asyncio.run(
        run_load(
            database_url="postgresql+psycopg://serviceflow:serviceflow_local_only@127.0.0.1:55432/serviceflow_test",
            rate=5,
            duration=2,
            concurrency=16,
            output=report_path,
        )
    )

    saved = json.loads(report_path.read_text())
    assert saved["metrics"]["planned"] == 10
    assert saved["metrics"]["completed"] == 10
    assert saved["budget_unchanged"] is True
    assert saved["database_counts"] == saved["expected_database_counts"]
    assert saved["database_counts"]["conversation_turns_completed"] == 1
    assert saved["metrics"]["non_model_latency_ms"]["sample_count"] == 9
    assert saved["measurement_definitions"]["percentile_method"] == (
        "nearest-rank: ceil(sample_count * percentile)"
    )
    assert report["settings"]["llm_mode"] == "fake"
