import asyncio

import pytest

from ops.load_test import RequestRecord, _run_arrivals, _write_report, compute_metrics, percentile


def test_percentile_is_empty_safe_and_uses_nearest_rank_method():
    assert percentile([], 0.95) is None
    assert percentile([1.0, 2.0, 100.0], 0.95) == 100.0


def test_metrics_keep_partial_failures_late_and_dropped_rows_in_denominator():
    records = [
        RequestRecord(0.0, 0.0, 0.010, "GET /api/assets", "completed", 200),
        RequestRecord(0.1, 0.125, 0.150, "GET /api/slots", "failed", 503, "HTTP_503"),
        RequestRecord(
            0.2,
            None,
            None,
            "POST /api/conversations/{id}/messages",
            "dropped",
            error_code="CANCELLED",
        ),
    ]

    metrics = compute_metrics(records, planned=4, elapsed_seconds=2.0)

    assert metrics["planned"] == 4
    assert metrics["recorded"] == 3
    assert metrics["missing"] == 1
    assert metrics["completed"] == 1
    assert metrics["failed"] == 1
    assert metrics["dropped"] == 1
    assert metrics["late"] == 1
    assert metrics["status_histogram"] == {"200": 1, "503": 1}
    assert metrics["error_histogram"] == {"CANCELLED": 1, "HTTP_503": 1}
    assert metrics["latency_ms"]["sample_count"] == 2
    assert metrics["latency_ms"]["p95"] == 25.0
    assert metrics["end_to_end_ms"]["sample_count"] == 2
    assert metrics["end_to_end_ms"]["p95"] == 50.0
    assert metrics["actual_throughput_rps"] == 0.5


def test_interrupted_arrivals_return_one_dropped_row_per_plan_without_raising():
    async def interrupted():
        task = asyncio.create_task(
            _run_arrivals(
                "http://127.0.0.1:1",
                rate=10,
                duration=2,
                concurrency=16,
                accounts=[{"token": "synthetic"}],
                conversation_ids=["00000000-0000-0000-0000-000000000000"],
            )
        )
        await asyncio.sleep(0)
        task.cancel()
        return await task

    records, interrupted_flag = asyncio.run(interrupted())

    assert interrupted_flag is True
    assert len(records) == 20
    assert all(record.outcome in {"dropped", "failed"} for record in records)


def test_report_writer_is_exclusive_and_never_overwrites(tmp_path):
    output = tmp_path / "load.json"
    _write_report(output, {"first": True})
    with pytest.raises(FileExistsError):
        _write_report(output, {"first": False})
    assert output.read_text() == '{\n  "first": true\n}\n'


def test_non_model_percentile_includes_conversation_creation_latency():
    records = [
        RequestRecord(0, 0, 0.01, "GET /api/assets", "completed", 200),
        RequestRecord(1, 1, 2, "POST /api/conversations", "completed", 201),
        RequestRecord(2, 2, 10, "POST /api/conversations/{id}/messages", "completed", 200),
    ]
    metrics = compute_metrics(records, planned=3, elapsed_seconds=10)
    assert metrics["non_model_latency_ms"]["sample_count"] == 2
    assert metrics["non_model_latency_ms"]["p95"] == 1000.0
