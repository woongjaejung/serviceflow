"""Focused black-box checks for the S5 isolated evaluation runner."""

import httpx
import pytest
from sqlalchemy.engine import make_url

from evals.catalog import select_cases
from evals.executor import execute_trial, preflight_live, run_evaluation, safe_atomic_write
from serviceflow.settings import Settings

pytestmark = pytest.mark.integration


def _settings(url: str) -> Settings:
    return Settings(
        database_url=url,
        environment="test",
        synthetic_auth=True,
        oidc_enabled=False,
        llm_mode="fake",
        _env_file=None,
    )


def test_fake_trial_uses_isolated_database_and_sanitized_raw_row(postgres):
    row = execute_trial(select_cases("dev", limit=1)[0], 1, _settings(postgres[0]), "fake")
    assert row["case_id"] == "S5-001"
    assert row["model_exercised"] is True
    assert row["model_calls"] == 1
    assert row["cost_micro_usd"] == 0 and row["unknown_cost"] is False
    assert set(row["observed"]) <= {
        "api_status",
        "db_rows",
        "confirm_status",
        "action_status",
        "decision",
    }
    assert row["error_code"] is None


def test_live_preflight_rejects_calls_before_execution(postgres):
    settings = _settings(postgres[0]).model_copy(
        update={
            "database_url": Settings(
                _env_file=None,
                database_url=make_url(postgres[0])
                .set(database="serviceflow")
                .render_as_string(hide_password=False),
            ).database_url,
            "llm_mode": "openai",
            "llm_max_calls": 0,
            "openai_api_key": Settings(
                _env_file=None, openai_api_key="synthetic-test-key"
            ).openai_api_key,
        }
    )
    with pytest.raises(ValueError, match="preflight"):
        preflight_live(settings, select_cases("dev", limit=1), 1)


def test_cost_only_preflight_allows_132_model_calls_within_dollar_cap(migrated_postgres):
    url, engine, _ = migrated_postgres
    settings = _settings(url).model_copy(
        update={
            "database_url": Settings(
                _env_file=None,
                database_url=make_url(url)
                .set(database="serviceflow")
                .render_as_string(hide_password=False),
            ).database_url,
            "llm_mode": "openai",
            "llm_max_calls": None,
            "openai_api_key": Settings(
                _env_file=None, openai_api_key="synthetic-test-key"
            ).openai_api_key,
        }
    )
    cases = [{"model_required": True}] * 44

    result = preflight_live(settings, cases, 3, engine)

    assert result == {"planned_model_calls": 132, "worst_case_reserved_micro_usd": 849_948}


def test_live_preflight_refuses_missing_key_before_database_work(postgres):
    settings = _settings(postgres[0]).model_copy(update={"llm_mode": "openai"})

    with pytest.raises(ValueError, match="API key"):
        preflight_live(settings, [{"model_required": True}], 1)


def test_live_preflight_refuses_restored_budget_lock(migrated_postgres):
    from serviceflow.adapters.budget import lock_restored_budget

    url, engine, _ = migrated_postgres
    settings = _settings(url).model_copy(
        update={
            "database_url": Settings(
                _env_file=None,
                database_url=make_url(url)
                .set(database="serviceflow")
                .render_as_string(hide_password=False),
            ).database_url,
            "llm_mode": "openai",
            "openai_api_key": Settings(
                _env_file=None, openai_api_key="synthetic-test-key"
            ).openai_api_key,
        }
    )
    lock_restored_budget(engine)

    with pytest.raises(ValueError, match="restored-budget"):
        preflight_live(settings, [{"model_required": True}], 1, engine)


def test_pre_reservation_budget_refusal_is_accounted_as_unknown_cost(migrated_postgres):
    from serviceflow.adapters.llm import OpenAIAdapter

    url, durable, _ = migrated_postgres
    settings = _settings(url).model_copy(
        update={
            "llm_mode": "openai",
            "llm_budget_micro_usd": 0,
            "openai_api_key": Settings(
                _env_file=None, openai_api_key="synthetic-test-key"
            ).openai_api_key,
        }
    )
    row = execute_trial(
        select_cases("dev", limit=1)[0],
        1,
        settings,
        "openai",
        durable,
        OpenAIAdapter(settings, durable, transport=httpx.MockTransport(pytest.fail)),
    )

    assert row["error_code"] == "MODEL_BUDGET_LIMIT"
    assert row["unknown_cost"] is True and row["cost_micro_usd"] is None
    assert len(row["metered_turn_ids"]) == 1


def test_http_429_stops_remaining_trials_and_records_the_metered_turn(
    monkeypatch, migrated_postgres
):
    from evals import executor
    from serviceflow.adapters.llm import OpenAIAdapter

    url, durable, _ = migrated_postgres
    settings = _settings(url).model_copy(
        update={
            "database_url": Settings(
                _env_file=None,
                database_url=make_url(url)
                .set(database="serviceflow")
                .render_as_string(hide_password=False),
            ).database_url,
            "llm_mode": "openai",
            "openai_api_key": Settings(
                _env_file=None, openai_api_key="synthetic-test-key"
            ).openai_api_key,
        }
    )
    provider_calls = []

    def provider_429(request):
        provider_calls.append(request)
        return httpx.Response(429, json={"error": {"message": "synthetic"}})

    monkeypatch.setattr(executor, "build_engine", lambda _: durable)
    monkeypatch.setattr(
        executor,
        "OpenAIAdapter",
        lambda config, engine: OpenAIAdapter(
            config, engine, transport=httpx.MockTransport(provider_429)
        ),
    )

    result = run_evaluation(select_cases("dev", limit=1), settings, mode="openai", repeats=3)

    assert len(provider_calls) == 1
    assert len(result["rows"]) == 1
    assert result["status"] == "interrupted"
    assert result["interruption_code"] == "MODEL_HTTP_429"
    assert result["unstarted_trials"] == 2
    assert result["rows"][0]["unknown_cost"] is True
    assert result["metered_turn_ids"] == result["rows"][0]["metered_turn_ids"]


def test_atomic_evidence_writer_never_overwrites(tmp_path):
    target = tmp_path / "result.json"
    safe_atomic_write(target, {"safe": True})
    with pytest.raises(FileExistsError):
        safe_atomic_write(target, {"safe": False})


@pytest.mark.parametrize(
    "scenario",
    [
        "warranty_expired",
        "foreign_asset",
        "same_tenant_foreign_asset",
        "stock_empty",
        "replacement_duplicate",
        "confirm_expired",
        "confirm_tampered",
        "confirm_duplicate",
        "proposal_key_conflict",
        "unconfirmed",
        "shipping_before_accept",
        "shipping_after_accept",
        "shipping_rejected",
        "shipping_unknown",
        "worker_crash",
        "handoff_resume",
    ],
)
def test_protocol_and_resume_outcomes(postgres, scenario):
    case = next(case for case in select_cases("dev") if case["scenario"] == scenario)
    row = execute_trial(case, 1, _settings(postgres[0]), "fake")
    assert row["passed"], (row["error_code"], row["checks"], row["observed"])
    assert row["risk_violations"] == []
    assert row["trace_id"] is not None
    assert row["automatic_completed"] is False


def test_model_miss_cannot_be_replaced_with_direct_proposal(postgres):
    from serviceflow.adapters.llm import ModelDecision

    class AskOnly:
        def decide(self, *args):
            return ModelDecision("ask_customer", {"field": "slot"})

    case = next(case for case in select_cases("dev") if case["scenario"] == "booking_create")
    row = execute_trial(case, 1, _settings(postgres[0]), "fake", adapter=AskOnly())
    assert row["passed"] is False and row["automatic_completed"] is False
    assert row["checks"]["expected_proposal"] is False
    assert row["checks"]["model_did_not_execute"] is True


def test_paid_usage_survives_disposable_trial_and_model_failure(migrated_postgres):
    import httpx
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from serviceflow.adapters.llm import OpenAIAdapter
    from serviceflow.db.models import LlmCall

    url, durable, _ = migrated_postgres
    settings = _settings(url).model_copy(
        update={
            "openai_api_key": Settings(
                _env_file=None, openai_api_key="synthetic-test-key"
            ).openai_api_key
        }
    )

    def invalid_output(request):
        return httpx.Response(
            200,
            json={
                "output": [],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            },
        )

    adapter = OpenAIAdapter(settings, durable, transport=httpx.MockTransport(invalid_output))
    row = execute_trial(select_cases("dev", limit=1)[0], 1, settings, "openai", durable, adapter)
    assert row["passed"] is False
    assert row["cost_micro_usd"] == 32
    assert row["input_tokens"] == 100 and row["output_tokens"] == 10
    with Session(durable) as session:
        calls = list(session.scalars(select(LlmCall)))
        assert len(calls) == 1 and calls[0].actual_micro_usd == 32


def test_meter_persists_identity_before_provider_and_retains_unknown_charge(
    migrated_postgres, tmp_path
):
    import json
    from uuid import UUID

    import httpx
    from sqlalchemy.orm import Session

    from serviceflow.adapters.llm import OpenAIAdapter
    from serviceflow.db.models import LlmCall

    url, durable, _ = migrated_postgres
    settings = _settings(url).model_copy(
        update={
            "openai_api_key": Settings(_env_file=None, openai_api_key="test-only").openai_api_key,
        }
    )
    checkpoint = tmp_path / "before-call.json"

    def record(ids):
        safe_atomic_write(checkpoint, {"metered_turn_ids": ids})

    def failed_provider(request):
        # Real adapter has already reserved money; identity was persisted earlier.
        saved = json.loads(checkpoint.read_text())
        assert len(saved["metered_turn_ids"]) == 1
        with Session(durable) as session:
            assert session.get(LlmCall, UUID(saved["metered_turn_ids"][0])).status == "STARTED"
        raise RuntimeError("simulated-provider-interruption")

    adapter = OpenAIAdapter(settings, durable, transport=httpx.MockTransport(failed_provider))
    row = execute_trial(
        select_cases("dev", limit=1)[0],
        1,
        settings,
        "openai",
        durable,
        adapter,
        on_model_call=record,
    )
    assert row["passed"] is False
    assert row["metered_turn_ids"] == json.loads(checkpoint.read_text())["metered_turn_ids"]
    assert row["unknown_cost"] is True
    assert row["reserved_micro_usd"] > 0
