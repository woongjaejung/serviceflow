import pytest


def test_live_metrics_count_http_200_turn_failure_as_failed():
    from ops.live_load_test import LiveRecord, compute_live_metrics

    metrics = compute_live_metrics(
        [
            LiveRecord(0, 0.0, started_at=0.0, ended_at=0.01, outcome="completed", status_code=200),
            LiveRecord(
                1,
                0.0,
                started_at=0.0,
                ended_at=0.02,
                outcome="failed",
                status_code=200,
                error_code="TURN_FAILED",
            ),
            LiveRecord(2, 0.0, outcome="unstarted", error_code="STOPPED"),
        ]
    )

    assert metrics["planned"] == 3
    assert metrics["completed"] == 1
    assert metrics["failed"] == 1
    assert metrics["unstarted"] == 1
    assert metrics["status_histogram"] == {"200": 2}
    assert metrics["error_histogram"] == {"STOPPED": 1, "TURN_FAILED": 1}


def test_manifest_writer_refuses_existing_output(tmp_path):
    from ops.live_load_test import write_private_manifest

    output = tmp_path / "live.json"
    write_private_manifest(output, {"state": "claimed"})
    with pytest.raises(FileExistsError):
        write_private_manifest(output, {"state": "claimed-again"})
    assert output.stat().st_mode & 0o777 == 0o600


def test_live_cli_rejects_test_budget_database(tmp_path):
    import pytest

    from ops.live_load_test import _preflight
    from serviceflow.settings import Settings

    settings = Settings(
        _env_file=None, database_url="postgresql+psycopg://localhost/serviceflow_test"
    )
    with pytest.raises(ValueError, match="durable non-test"):
        _preflight(settings, 60, tmp_path / "report.json")


def test_live_cli_rejects_smaller_batch(monkeypatch):
    import pytest

    from ops.live_load_test import main

    monkeypatch.setattr("sys.argv", ["live_load_test.py", "--live", "--requests", "1"])
    with pytest.raises(SystemExit, match="exactly 60"):
        main()
