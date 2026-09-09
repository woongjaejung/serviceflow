import pytest
from pydantic import ValidationError

from serviceflow.settings import Settings


@pytest.mark.parametrize("environment", ["production", "staging"])
def test_synthetic_identity_cannot_start_outside_local_environments(environment):
    with pytest.raises(ValidationError, match="synthetic"):
        Settings(environment=environment, synthetic_auth=True, _env_file=None)


def test_unknown_environment_fails_closed():
    with pytest.raises(ValidationError):
        Settings(environment="prodution", _env_file=None)


def test_database_url_is_not_exposed_in_configuration_repr():
    settings = Settings(
        database_url="postgresql+psycopg://user:private-password@127.0.0.1/db",
        _env_file=None,
    )
    assert "private-password" not in repr(settings)


def test_non_postgresql_database_rejected():
    with pytest.raises(ValidationError):
        Settings(database_url="sqlite:///test.db", _env_file=None)


def test_api_key_is_redacted_and_does_not_activate_paid_model():
    from serviceflow.adapters.llm import FakeAdapter, build_adapter

    settings = Settings(openai_api_key="synthetic-test-only-secret", _env_file=None)
    assert "synthetic-test-only-secret" not in repr(settings)
    assert settings.llm_mode == "fake"
    assert isinstance(build_adapter(settings, None), FakeAdapter)


def test_explicit_call_expansion_keeps_dollar_and_concurrency_caps():
    settings = Settings(llm_max_calls=100, _env_file=None)
    assert settings.llm_max_calls == 100
    assert settings.llm_budget_micro_usd == 1_000_000
    assert Settings(_env_file=None).llm_max_calls == 20
    for invalid in [
        {"llm_max_calls": 101},
        {"llm_budget_micro_usd": 1_000_001},
        {"model_max_inflight": 4},
    ]:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **invalid)


@pytest.mark.parametrize("value", [None, "none", " NONE "])
def test_cost_only_call_cap_accepts_none_without_relaxing_numeric_bounds(value):
    assert Settings(llm_max_calls=value, _env_file=None).llm_max_calls is None


def test_zero_call_cap_remains_a_real_call_cap():
    assert Settings(llm_max_calls=0, _env_file=None).llm_max_calls == 0
