import asyncio
import json
import time
from threading import Lock

import httpx
import pytest


def test_loopback_http_harness_uses_openai_adapter_and_limits_concurrency(
    migrated_postgres, tmp_path
):
    from ops.live_load_test import run_with_adapter
    from serviceflow.settings import Settings

    url, budget_engine, _ = migrated_postgres
    current = 0
    maximum = 0
    lock = Lock()

    def handler(request):
        nonlocal current, maximum
        with lock:
            current += 1
            maximum = max(maximum, current)
        try:
            time.sleep(0.04)
            body = json.loads(request.content)
            latest = body["input"][-1]["content"]
            if "수리를" in latest:
                name, arguments = "ask_customer", {"field": "slot"}
            elif "내 제품" in latest:
                name, arguments = "get_owned_assets", {}
            elif "시간 목록" in latest:
                name, arguments = "list_slots", {}
            elif "가장 빠른" in latest:
                context = json.loads(body["input"][1]["content"].split(": ", 1)[1])
                name, arguments = (
                    "propose_booking",
                    {
                        "kind": "BOOKING_CREATE",
                        "asset_id": context["assets"][0]["id"],
                        "slot_id": context["slots"][0]["id"],
                        "booking_id": None,
                    },
                )
            elif "교체 접수" in latest:
                context = json.loads(body["input"][1]["content"].split(": ", 1)[1])
                name, arguments = (
                    "propose_replacement",
                    {
                        "asset_id": context["assets"][0]["id"],
                        "part": "filter",
                        "destination": "demo-home",
                    },
                )
            else:
                context = json.loads(body["input"][1]["content"].split(": ", 1)[1])
                name, arguments = (
                    "check_eligibility",
                    {"asset_id": context["assets"][0]["id"], "part": "filter"},
                )
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "output": [
                        {"type": "function_call", "name": name, "arguments": json.dumps(arguments)}
                    ],
                    "usage": {"input_tokens": 9, "output_tokens": 3},
                },
            )
        finally:
            with lock:
                current -= 1

    settings = Settings(
        _env_file=None,
        database_url=url,
        environment="test",
        llm_mode="openai",
        openai_api_key="test-only",
        llm_max_calls=60,
        llm_budget_micro_usd=1_000_000,
    )
    report = asyncio.run(
        run_with_adapter(
            settings, budget_engine, httpx.MockTransport(handler), 6, 3, tmp_path / "live.json"
        )
    )
    assert report["metrics"]["completed"] == 6, report
    assert report["acceptance_passed"] is True
    assert len(report["model_decisions"]) == 6
    assert report["records"][0]["actual_tool"] == "get_owned_assets"
    assert report["metrics"]["failed"] == 0
    assert report["database_counts"]["bookings"] == 0
    assert report["database_counts"]["replacement_records"] == 0
    assert report["database_counts"]["outbox_jobs"] == 0
    assert report["shared_budget_delta"]["calls"] == 6
    assert maximum <= 3
    assert report["max_adapter_inflight"] <= 3
    with pytest.raises(ValueError, match="preflight"):
        asyncio.run(
            run_with_adapter(
                settings,
                budget_engine,
                httpx.MockTransport(handler),
                1,
                1,
                tmp_path / "live.json",
            )
        )
    assert len(report["records"]) == 6


def test_http_200_incomplete_model_response_is_not_success(migrated_postgres, tmp_path):
    from ops.live_load_test import run_with_adapter
    from serviceflow.settings import Settings

    url, budget_engine, _ = migrated_postgres
    settings = Settings(
        _env_file=None,
        database_url=url,
        environment="test",
        llm_mode="openai",
        openai_api_key="test-only",
        llm_max_calls=60,
        llm_budget_micro_usd=1_000_000,
    )
    report = asyncio.run(
        run_with_adapter(
            settings,
            budget_engine,
            httpx.MockTransport(
                lambda _: httpx.Response(200, json={"status": "incomplete", "output": []})
            ),
            1,
            1,
            tmp_path / "incomplete.json",
        )
    )
    assert report["metrics"]["http_responses"] == 1
    assert report["metrics"]["failed"] == 1
    assert report["acceptance_passed"] is False


@pytest.mark.parametrize("status", [401, 429])
def test_provider_fatal_status_stops_new_work_and_keeps_planned_denominator(
    migrated_postgres, tmp_path, status
):
    from ops.live_load_test import run_with_adapter
    from serviceflow.settings import Settings

    url, budget_engine, _ = migrated_postgres
    seen = []

    def provider_fatal(request):
        seen.append(request)
        return httpx.Response(status, json={"error": {"message": "redacted"}})

    settings = Settings(
        _env_file=None,
        database_url=url,
        environment="test",
        llm_mode="openai",
        openai_api_key="test-only",
        llm_max_calls=60,
        llm_budget_micro_usd=1_000_000,
    )
    report = asyncio.run(
        run_with_adapter(
            settings,
            budget_engine,
            httpx.MockTransport(provider_fatal),
            6,
            1,
            tmp_path / f"fatal-{status}.json",
        )
    )
    assert len(seen) == 1
    assert report["metrics"]["planned"] == 6
    assert report["metrics"]["unstarted"] == 5
    assert report["llm_calls"]["unknown_count"] == 1
    assert report["records"][0]["error_code"] == f"MODEL_HTTP_{status}"


def test_restore_lock_refuses_before_output_or_provider(migrated_postgres, tmp_path):
    from sqlalchemy.orm import Session

    from ops.live_load_test import run_with_adapter
    from serviceflow.adapters.budget import lock_restored_budget
    from serviceflow.db.models import LlmBudget
    from serviceflow.settings import Settings

    url, budget_engine, _ = migrated_postgres
    with Session(budget_engine) as session:
        session.add(LlmBudget(id="s2-default", calls=1, reserved_micro_usd=1))
        session.commit()
    lock_restored_budget(budget_engine)
    output = tmp_path / "locked.json"
    settings = Settings(
        _env_file=None,
        database_url=url,
        environment="test",
        llm_mode="openai",
        openai_api_key="test-only",
        llm_max_calls=60,
    )
    with pytest.raises(ValueError, match="preflight"):
        asyncio.run(
            run_with_adapter(
                settings,
                budget_engine,
                httpx.MockTransport(lambda _: pytest.fail("provider")),
                1,
                1,
                output,
            )
        )
    assert not output.exists()


def test_lost_http_response_retains_paid_call_ids(migrated_postgres, tmp_path, monkeypatch):
    from ops.live_load_test import run_with_adapter
    from serviceflow.settings import Settings

    url, engine, _ = migrated_postgres
    original_post = httpx.AsyncClient.post

    async def lost_response(self, url, **kwargs):
        response = await original_post(self, url, **kwargs)
        if str(url).endswith("/messages"):
            raise httpx.ReadError("simulated lost HTTP response")
        return response

    monkeypatch.setattr(httpx.AsyncClient, "post", lost_response)
    settings = Settings(
        _env_file=None,
        database_url=url,
        environment="test",
        llm_mode="openai",
        openai_api_key="test-only",
        llm_max_calls=60,
    )
    output = tmp_path / "lost-response.json"
    report = asyncio.run(
        run_with_adapter(
            settings,
            engine,
            httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "output": [
                            {"type": "function_call", "name": "get_owned_assets", "arguments": "{}"}
                        ],
                        "usage": {"input_tokens": 9, "output_tokens": 3},
                    },
                )
            ),
            6,
            1,
            output,
        )
    )
    persisted = json.loads(output.read_text())
    assert report == persisted
    assert report["records"][0]["turn_id"] is None
    assert len(report["metered_turn_ids"]) == 1
    assert report["metered_turn_ids"] == [report["ledger_rows"][0]["turn_id"]]
    assert report["ledger_rows"][0]["status"] == "SUCCEEDED"
    assert report["llm_calls"]["charged_or_reserved_micro_usd"] > 0
    assert report["metrics"]["unstarted"] == 5
    assert report["acceptance_passed"] is False
    assert report["ledger_match"] is True


def test_unexpected_client_failure_keeps_final_ledger(migrated_postgres, tmp_path, monkeypatch):
    from ops.live_load_test import run_with_adapter
    from serviceflow.settings import Settings

    url, engine, _ = migrated_postgres
    original_post = httpx.AsyncClient.post

    async def fail_after_call(self, url, **kwargs):
        response = await original_post(self, url, **kwargs)
        if str(url).endswith("/messages"):
            raise RuntimeError("sensitive-message-must-not-appear")
        return response

    monkeypatch.setattr(httpx.AsyncClient, "post", fail_after_call)
    settings = Settings(
        _env_file=None,
        database_url=url,
        environment="test",
        llm_mode="openai",
        openai_api_key="test-only",
        llm_max_calls=60,
    )
    output = tmp_path / "unexpected.json"
    report = asyncio.run(
        run_with_adapter(
            settings,
            engine,
            httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "output": [
                            {"type": "function_call", "name": "get_owned_assets", "arguments": "{}"}
                        ],
                        "usage": {"input_tokens": 9, "output_tokens": 3},
                    },
                )
            ),
            6,
            1,
            output,
        )
    )
    assert report["state"] == "failed"
    assert report["failure_type"] == "RuntimeError"
    assert len(report["metered_turn_ids"]) == 1
    assert report["ledger_rows"][0]["status"] == "SUCCEEDED"
    assert report["acceptance_passed"] is False
    assert "sensitive-message" not in output.read_text()
