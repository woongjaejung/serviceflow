import json

import pytest


def _case() -> dict[str, object]:
    return {"id": "S5-001", "model_required": True}


def test_live_full_selection_is_an_explicit_opt_in(monkeypatch, tmp_path):
    from evals import run
    from serviceflow.settings import Settings

    output = tmp_path / "full.json"
    calls = []
    monkeypatch.setattr(
        "sys.argv",
        [
            "run.py",
            "--mode",
            "openai",
            "--live",
            "--split",
            "all",
            "--repeats",
            "3",
            "--output",
            str(output),
        ],
    )
    monkeypatch.setattr(run, "select_cases", lambda *_: [_case()])
    monkeypatch.setattr(run, "Settings", lambda: Settings(_env_file=None, llm_max_calls=None))
    monkeypatch.setattr(run, "catalog_sha256", lambda: "catalog")
    monkeypatch.setattr(run, "code_sha256", lambda: "code")

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        assert output.exists(), "live output must be claimed before any evaluation call"
        return {
            "rows": [],
            "summary": run.summarize([]),
            "status": "completed",
            "unstarted_trials": 3,
            "metered_turn_ids": [],
        }

    monkeypatch.setattr(run, "run_evaluation", fake_run)

    assert run.main() == 0
    assert len(calls) == 1
    assert calls[0][1]["repeats"] == 3
    assert json.loads(output.read_text())["status"] == "completed"


def test_bounded_dev_live_selection_remains_allowed(monkeypatch, tmp_path):
    from evals import run
    from serviceflow.settings import Settings

    monkeypatch.setattr(
        "sys.argv",
        [
            "run.py",
            "--mode",
            "openai",
            "--live",
            "--split",
            "dev",
            "--limit",
            "1",
            "--output",
            str(tmp_path / "dev.json"),
        ],
    )
    monkeypatch.setattr(run, "select_cases", lambda *_: [_case()])
    monkeypatch.setattr(run, "Settings", lambda: Settings(_env_file=None, llm_max_calls=None))
    monkeypatch.setattr(run, "catalog_sha256", lambda: "catalog")
    monkeypatch.setattr(run, "code_sha256", lambda: "code")
    monkeypatch.setattr(
        run,
        "run_evaluation",
        lambda *_args, **_kwargs: {
            "rows": [],
            "summary": run.summarize([]),
            "status": "completed",
            "unstarted_trials": 1,
            "metered_turn_ids": [],
        },
    )

    assert run.main() == 0


def test_live_preflight_never_starts_evaluation_or_prints_key(monkeypatch, tmp_path, capsys):
    from evals import run
    from serviceflow.settings import Settings

    monkeypatch.setattr(
        "sys.argv",
        ["run.py", "--mode", "openai", "--split", "all", "--repeats", "3", "--preflight"],
    )
    monkeypatch.setattr(run, "select_cases", lambda *_: [_case()])
    monkeypatch.setattr(
        run,
        "Settings",
        lambda: Settings(_env_file=None, openai_api_key="must-not-print", llm_max_calls=None),
    )
    monkeypatch.setattr(
        run,
        "preflight_live",
        lambda *_: {"planned_model_calls": 132, "worst_case_reserved_micro_usd": 849_948},
    )
    monkeypatch.setattr(
        run, "run_evaluation", lambda *_args, **_kwargs: pytest.fail("must not run")
    )

    assert run.main() == 0
    assert "must-not-print" not in capsys.readouterr().out


def test_existing_live_output_prevents_evaluation(monkeypatch, tmp_path):
    from evals import run
    from serviceflow.settings import Settings

    output = tmp_path / "claimed.json"
    output.write_text("{}")
    monkeypatch.setattr(
        "sys.argv",
        [
            "run.py",
            "--mode",
            "openai",
            "--live",
            "--split",
            "all",
            "--repeats",
            "3",
            "--output",
            str(output),
        ],
    )
    monkeypatch.setattr(run, "select_cases", lambda *_: [_case()])
    monkeypatch.setattr(run, "Settings", lambda: Settings(_env_file=None, llm_max_calls=None))
    monkeypatch.setattr(
        run, "run_evaluation", lambda *_args, **_kwargs: pytest.fail("must not run")
    )

    with pytest.raises(SystemExit):
        run.main()


def test_live_call_identity_is_durable_before_interrupted_trial(monkeypatch, tmp_path):
    from evals import run
    from serviceflow.settings import Settings

    monkeypatch.chdir(tmp_path)
    output = tmp_path / "interrupted.json"
    monkeypatch.setattr(
        "sys.argv",
        [
            "run.py",
            "--mode",
            "openai",
            "--live",
            "--split",
            "dev",
            "--limit",
            "1",
            "--output",
            str(output),
        ],
    )
    monkeypatch.setattr(run, "select_cases", lambda *_: [_case()])
    monkeypatch.setattr(run, "Settings", lambda: Settings(_env_file=None, llm_max_calls=None))
    monkeypatch.setattr(run, "catalog_sha256", lambda: "catalog")
    monkeypatch.setattr(run, "code_sha256", lambda: "code")
    call_id = "24335785-d991-4dc4-ad6c-d3b8cf186986"

    def interrupted(*args, **kwargs):
        kwargs["on_model_call"]("S5-001", 1, [call_id])
        # Simulate process interruption before a completed row can be returned.
        raise KeyboardInterrupt

    monkeypatch.setattr(run, "run_evaluation", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run.main()
    claimed = json.loads(output.read_text())
    assert claimed["metered_turn_ids"] == [call_id]
    assert claimed["pending_model_trial"] == {"case_id": "S5-001", "repetition": 1}
    checkpoint = json.loads((tmp_path / claimed["checkpoint"]).read_text())
    assert checkpoint["metered_turn_ids"] == [call_id]
    assert claimed["completed_trials"] == 0
