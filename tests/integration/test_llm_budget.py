import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from serviceflow.adapters.budget import budget_status, cost_micro_usd, finish_call, reserve_call
from serviceflow.adapters.llm import AdapterError, OpenAIAdapter
from serviceflow.db.models import LlmCall
from serviceflow.settings import Settings


def config(**kwargs):
    return Settings(_env_file=None, openai_api_key="synthetic-test-key", **kwargs)


def test_budget_concurrency_and_restart_keep_call_cap(migrated_postgres):
    engine = migrated_postgres[1]
    cfg = config(llm_max_calls=2)

    def attempt(_):
        try:
            reserve_call(engine, cfg, uuid4(), 1000)
            return "reserved"
        except AdapterError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(attempt, range(10)))
    assert results.count("reserved") == 2
    assert results.count("MODEL_CALL_LIMIT") == 8
    assert budget_status(engine, config(llm_max_calls=2))["calls"] == 2
    with pytest.raises(AdapterError, match="MODEL_CALL_LIMIT"):
        reserve_call(engine, config(llm_max_calls=2), uuid4(), 100)


def test_cost_only_call_cap_keeps_concurrent_reservations_bounded_by_dollars(migrated_postgres):
    engine = migrated_postgres[1]
    cfg = config(llm_max_calls=None)

    def attempt(_):
        try:
            reserve_call(engine, cfg, uuid4(), 1000)
            return "reserved"
        except AdapterError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(attempt, range(10)))

    assert results == ["reserved"] * 10
    assert budget_status(engine, cfg)["calls"] == 10


def test_zero_call_cap_still_refuses_reservation(migrated_postgres):
    with pytest.raises(AdapterError, match="MODEL_CALL_LIMIT"):
        reserve_call(migrated_postgres[1], config(llm_max_calls=0), uuid4(), 1000)


def test_budget_dollars_duplicate_and_unknown_charge(migrated_postgres):
    engine = migrated_postgres[1]
    cfg = config(llm_budget_micro_usd=2000)
    call_id = uuid4()
    reserve_call(engine, cfg, call_id, 1000)
    with pytest.raises(AdapterError, match="ALREADY_ATTEMPTED"):
        reserve_call(engine, cfg, call_id, 1000)
    with pytest.raises(AdapterError, match="BUDGET_LIMIT"):
        reserve_call(engine, cfg, uuid4(), 1000)
    finish_call(engine, call_id, None, 20, "MODEL_TIMEOUT")
    assert budget_status(engine, cfg)["charged_or_reserved_usd"] == cost_micro_usd(1000, 1024) / 1e6
    with Session(engine) as session:
        assert session.get(LlmCall, call_id).status == "UNKNOWN"


def test_usage_includes_reasoning_once_and_settlement_is_idempotent(migrated_postgres):
    engine = migrated_postgres[1]
    cfg = config()
    call_id = uuid4()
    reserve_call(engine, cfg, call_id, 1000)
    usage = {
        "input_tokens": 100,
        "output_tokens": 30,
        "output_tokens_details": {"reasoning_tokens": 20},
    }
    finish_call(engine, call_id, usage, 15, None)
    finish_call(engine, call_id, usage, 15, None)
    assert budget_status(engine, cfg)["charged_or_reserved_usd"] == cost_micro_usd(100, 30) / 1e6
    with Session(engine) as session:
        assert session.get(LlmCall, call_id).reasoning_tokens == 20


def test_wire_contract_usage_and_no_paid_retry(migrated_postgres):
    engine = migrated_postgres[1]
    cfg = config()
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        assert request.url == httpx.URL("https://api.openai.com/v1/responses")
        assert body["model"] == "gpt-5.6-luna"
        assert body["reasoning"] == {"effort": "none"}
        assert body["parallel_tool_calls"] is False
        assert body["store"] is False
        assert body["max_output_tokens"] == 1024
        assert all(
            t["strict"] and not t["parameters"]["additionalProperties"] for t in body["tools"]
        )
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "name": "ask_customer",
                        "arguments": '{"field":"slot"}',
                    }
                ],
                "usage": {
                    "input_tokens": 200,
                    "output_tokens": 10,
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            },
        )

    adapter = OpenAIAdapter(cfg, engine, transport=httpx.MockTransport(handler))
    cid = uuid4()
    assert adapter.decide(cid, {}, [{"role": "user", "content": "예약"}]).name == "ask_customer"
    with pytest.raises(AdapterError, match="ALREADY_ATTEMPTED"):
        adapter.decide(cid, {}, [{"role": "user", "content": "예약"}])
    assert len(seen) == 1


@pytest.mark.parametrize(
    "mode", ["timeout", "http_error", "too_large", "invalid_json", "incomplete"]
)
def test_failure_is_bounded_redacted_and_charged_without_retry(migrated_postgres, mode):
    engine = migrated_postgres[1]
    calls = []

    def handler(request):
        calls.append(request)
        if mode == "timeout":
            raise httpx.ReadTimeout("synthetic-test-key secret response")
        if mode == "http_error":
            return httpx.Response(401, text="synthetic-test-key secret response")
        if mode == "too_large":
            return httpx.Response(200, content=b"x" * 131073)
        if mode == "invalid_json":
            return httpx.Response(200, text="synthetic-test-key secret response")
        return httpx.Response(
            200,
            json={
                "status": "incomplete",
                "output": [],
                "usage": {"input_tokens": 10, "output_tokens": 1024},
            },
        )

    adapter = OpenAIAdapter(config(), engine, transport=httpx.MockTransport(handler))
    with pytest.raises(AdapterError) as caught:
        adapter.decide(uuid4(), {}, [{"role": "user", "content": "test"}])
    assert "synthetic-test-key" not in str(caught.value)
    assert len(calls) == 1
    with Session(engine) as session:
        call = session.scalars(select(LlmCall)).one()
        assert call.status in {"UNKNOWN", "FAILED"}
        assert "secret" not in (call.error_code or "")


def test_input_limit_prevents_external_call_and_reservation(migrated_postgres):
    engine = migrated_postgres[1]

    def forbidden(request):
        raise AssertionError("must not send")

    adapter = OpenAIAdapter(config(), engine, transport=httpx.MockTransport(forbidden))
    with pytest.raises(AdapterError, match="INPUT_LIMIT"):
        adapter.decide(uuid4(), {}, [{"role": "user", "content": "가" * 24000}])
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(LlmCall)) == 0


def test_restored_budget_blocks_provider_reservations_without_resetting_usage(migrated_postgres):
    from uuid import uuid4

    import pytest
    from sqlalchemy.orm import Session

    from serviceflow.adapters.budget import budget_status, lock_restored_budget, reserve_call
    from serviceflow.adapters.llm import AdapterError
    from serviceflow.db.models import LlmBudget
    from serviceflow.settings import Settings

    url, engine, _ = migrated_postgres
    settings = Settings(_env_file=None, database_url=url)
    with Session(engine) as session:
        session.add(LlmBudget(id="s2-default", calls=13, reserved_micro_usd=5342))
        session.commit()
    lock_restored_budget(engine)
    with pytest.raises(AdapterError) as error:
        reserve_call(engine, settings, uuid4(), 1000)
    assert error.value.code == "MODEL_RESTORE_REVIEW_REQUIRED"
    status = budget_status(engine, settings)
    assert status["calls"] == 13 and status["charged_or_reserved_usd"] == 0.005342
    assert status["restore_review_required"] is True
