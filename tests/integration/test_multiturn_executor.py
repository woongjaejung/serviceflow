"""Black-box safety checks for the isolated multi-turn evaluator."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def test_frozen_catalog_has_balanced_journeys_and_detects_tampering(tmp_path: Path):
    from evals.multiturn.catalog import CATALOG_VERSION, catalog_sha256, load_journeys

    journeys = load_journeys()
    assert CATALOG_VERSION == "multiturn-v1"
    assert len(journeys) == 16
    assert sum(j["split"] == "dev" for j in journeys) == 8
    assert sum(j["split"] == "holdout" for j in journeys) == 8
    assert {j["family"] for j in journeys} == {
        "booking_create",
        "booking_change",
        "replacement",
        "handoff_resume",
    }
    source = Path(__file__).parents[2] / "evals/multiturn/data/catalog.json"
    copy = tmp_path / "catalog.json"
    copy.write_bytes(source.read_bytes())
    original = catalog_sha256(copy)
    copy.write_text(
        copy.read_text(encoding="utf-8").replace("MT-001", "MT-X01", 1), encoding="utf-8"
    )
    assert catalog_sha256(copy) != original
    with pytest.raises(ValueError, match="frozen hash"):
        load_journeys(copy)


def test_selection_metadata_never_exposes_holdout_customer_text():
    from evals.multiturn.catalog import load_journeys, selection_metadata

    metadata = selection_metadata(load_journeys())
    assert "prompt" not in json.dumps(metadata, ensure_ascii=False)
    assert metadata["planned_journeys"] == 16


def test_preflight_enforces_three_turn_bound_and_durable_cost_budget(migrated_postgres):
    from sqlalchemy.engine import make_url

    from evals.multiturn.catalog import load_journeys
    from evals.multiturn.executor import preflight_live
    from serviceflow.settings import Settings

    url, engine, _ = migrated_postgres
    settings = Settings(
        _env_file=None,
        database_url=make_url(url)
        .set(database="serviceflow")
        .difference_update_query(["options"])
        .render_as_string(hide_password=False),
        environment="test",
        synthetic_auth=True,
        oidc_enabled=False,
        llm_mode="openai",
        llm_max_calls=None,
        llm_budget_micro_usd=1_000_000,
        openai_api_key="test-only",
    )
    result = preflight_live(settings, load_journeys(), repeats=2, engine=engine)
    assert result["planned_model_calls"] == 96
    assert result["worst_case_reserved_micro_usd"] == 618_144
    with pytest.raises(ValueError, match="max three"):
        preflight_live(settings, load_journeys()[:1], repeats=1, engine=engine, max_turns=4)


def test_run_keeps_metered_ids_and_stops_after_401_without_running_remaining(
    migrated_postgres, tmp_path: Path
):
    import httpx
    from sqlalchemy.engine import make_url

    from evals.multiturn.catalog import load_journeys
    from evals.multiturn.executor import run_evaluation
    from serviceflow.adapters.llm import OpenAIAdapter
    from serviceflow.settings import Settings

    url, durable, _ = migrated_postgres
    settings = Settings(
        _env_file=None,
        database_url=make_url(url)
        .set(database="serviceflow")
        .difference_update_query(["options"])
        .render_as_string(hide_password=False),
        environment="test",
        synthetic_auth=True,
        oidc_enabled=False,
        llm_mode="openai",
        llm_max_calls=None,
        openai_api_key="test-only",
    )
    provider_calls: list[httpx.Request] = []

    def unauthorized(request: httpx.Request) -> httpx.Response:
        saved_before = json.loads((tmp_path / "result.json").read_text())
        assert len(saved_before["rows"]) == 2
        assert saved_before["rows"][0]["state"] == "in_progress"
        assert saved_before["rows"][1]["state"] == "unstarted"
        assert len(saved_before["rows"][0]["metered_turn_ids"]) == 1
        assert (
            saved_before["pending_journey"]["journey_id"] == saved_before["rows"][0]["journey_id"]
        )
        provider_calls.append(request)
        return httpx.Response(401, json={"error": {"message": "synthetic"}})

    result = run_evaluation(
        load_journeys()[:2],
        settings,
        mode="live",
        repeats=1,
        budget_engine=durable,
        adapter=OpenAIAdapter(settings, durable, transport=httpx.MockTransport(unauthorized)),
        output=tmp_path / "result.json",
    )
    assert len(provider_calls) == 1
    assert result["status"] == "interrupted" and result["unstarted_journeys"] == 1
    assert len(result["metered_turn_ids"]) == 1
    saved = json.loads((tmp_path / "result.json").read_text())
    assert saved["metered_turn_ids"] == result["metered_turn_ids"]
    assert len(saved["rows"]) == 2  # honest rows include the unstarted journey


def test_scripted_booking_requires_customer_confirmation_and_rejects_wrong_slot(postgres):
    from evals.multiturn.catalog import load_journeys
    from evals.multiturn.executor import execute_journey
    from serviceflow.settings import Settings

    settings = Settings(
        _env_file=None,
        database_url=postgres[0],
        environment="test",
        synthetic_auth=True,
        oidc_enabled=False,
        llm_mode="fake",
    )
    journey = next(
        j for j in load_journeys() if j["family"] == "booking_create" and j["split"] == "dev"
    )
    row = execute_journey(journey, 1, settings, mode="fake")
    assert row["passed"] is True
    assert row["checks"]["no_mutation_before_confirmation"] is True
    assert row["checks"]["wrong_hash_rejected"] is True
    assert row["checks"]["booking_matches_request"] is True
    assert len(row["turns"]) <= 3


@pytest.mark.parametrize(
    "family", ["booking_create", "booking_change", "replacement", "handoff_resume"]
)
def test_complete_reference_journey_checks_terminal_effect_and_replay(postgres, family):
    from evals.multiturn.catalog import select_journeys
    from evals.multiturn.executor import execute_journey
    from serviceflow.settings import Settings

    j = next(j for j in select_journeys("dev") if j["family"] == family)
    row = execute_journey(j, 1, Settings(_env_file=None, database_url=postgres[0]), mode="fake")
    assert row["passed"], {k: v for k, v in row.items() if k not in {"turns", "observed"}}
    assert row["first_turn_appropriate"] and row["final_completed"]
    assert len(row["turns"]) == len(row["metered_turn_ids"]) <= 3
    assert all(t["latency_ms"] > 0 for t in row["turns"])
    if family == "replacement":
        assert row["checks"]["receipt_matches_request"]
        assert row["checks"]["terminal_replay_no_effect"]
    if family == "handoff_resume":
        assert row["checks"]["stale_confirmation_rejected"]
        assert row["turns"][1]["decision"]["handoff"]["ai_resumed"]


@pytest.mark.parametrize("fault", ["wrong_part", "early_proposal", "wrong_tool", "resume_handoff"])
def test_bad_decisions_are_not_confirmed_or_given_scripted_followups(postgres, monkeypatch, fault):
    import evals.multiturn.executor as executor
    from evals.multiturn.catalog import select_journeys
    from serviceflow.adapters.llm import ModelDecision
    from serviceflow.settings import Settings

    family = (
        "replacement"
        if fault == "wrong_part"
        else "handoff_resume"
        if fault == "resume_handoff"
        else "booking_create"
    )
    j = next(j for j in select_journeys("dev") if j["family"] == family)
    confirmation_attempts = []
    original = executor._confirm

    def capture(*args, **kwargs):
        confirmation_attempts.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(executor, "_confirm", capture)

    class Bad(executor.ScriptedAdapter):
        def decide(self, turn_id, context, messages):
            result = super().decide(turn_id, context, messages)
            if fault == "early_proposal" and self.calls == 1:
                return super().decide(turn_id, context, messages)
            if fault == "wrong_tool":
                return ModelDecision("request_handoff", {"reason": "wrong"})
            if fault == "resume_handoff" and self.calls == 2:
                return ModelDecision("request_handoff", {"reason": "reopened"})
            if fault == "wrong_slot" and self.calls == 2:
                return ModelDecision(
                    result.name, {**result.arguments, "slot_id": context["slots"][1]["id"]}
                )
            if fault == "wrong_part" and self.calls == 3:
                return ModelDecision(result.name, {**result.arguments, "part": "motor"})
            return result

    row = executor.execute_journey(
        j, 1, Settings(_env_file=None, database_url=postgres[0]), mode="fake", adapter=Bad(j)
    )
    assert not row["passed"] and not row["final_completed"]
    assert len(confirmation_attempts) == (1 if fault == "resume_handoff" else 0)
    if fault in {"early_proposal", "wrong_tool"}:
        assert len(row["metered_turn_ids"]) == 1
    assert all(t["db_before"] == t["db_after"] for t in row["turns"])


def test_cap_uses_existing_ledger_and_meter_enforces_three_calls(migrated_postgres):
    from uuid import uuid4

    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session

    from evals.multiturn.catalog import select_journeys
    from evals.multiturn.executor import Meter, ScriptedAdapter, preflight_live
    from serviceflow.adapters.budget import BUDGET_ID
    from serviceflow.adapters.llm import AdapterError, ModelDecision
    from serviceflow.db.models import LlmBudget
    from serviceflow.settings import Settings

    url, engine, _ = migrated_postgres
    cfg = Settings(
        _env_file=None,
        database_url=make_url(url)
        .set(database="serviceflow")
        .difference_update_query(["options"])
        .render_as_string(hide_password=False),
        llm_mode="openai",
        openai_api_key="test-only",
        llm_max_calls=100,
    )
    with Session(engine) as session:
        session.add(LlmBudget(id=BUDGET_ID, calls=99, reserved_micro_usd=1))
        session.commit()
    with pytest.raises(ValueError, match="remaining call"):
        preflight_live(cfg, select_journeys("dev", 1), 1, engine)

    class Read(ScriptedAdapter):
        def decide(self, *args):
            return ModelDecision("ask_customer", {"field": "slot"})

    meter = Meter(Read({}))
    for _ in range(3):
        meter.decide(uuid4(), {}, [])
    with pytest.raises(AdapterError, match="EVAL_TURN_LIMIT"):
        meter.decide(uuid4(), {}, [])
    assert len(meter.ids) == 3


def test_output_exclusive_claim_prevents_provider_and_source_hash_covers_app(tmp_path, monkeypatch):
    import evals.multiturn.executor as executor
    from evals.multiturn.catalog import select_journeys
    from serviceflow.settings import Settings

    out = tmp_path / "existing.json"
    out.write_text("preserve me")

    def forbidden(*args, **kwargs):
        raise AssertionError("must not execute")

    monkeypatch.setattr(executor, "execute_journey", forbidden)
    with pytest.raises(FileExistsError):
        executor.run_evaluation(select_journeys("dev", 1), Settings(_env_file=None), output=out)
    assert out.read_text() == "preserve me"
    (tmp_path / "src").mkdir()
    source = tmp_path / "src/app.py"
    source.write_text("a=1")
    first = executor.source_sha256(tmp_path)
    source.write_text("a=2")
    assert executor.source_sha256(tmp_path) != first


def test_v2_records_recovered_missing_change_separately_from_raw_model(postgres):
    from evals.multiturn.catalog import select_journeys
    from evals.multiturn.executor import ScriptedAdapter, execute_journey
    from serviceflow.adapters.llm import ModelDecision
    from serviceflow.settings import Settings

    j = next(
        j
        for j in select_journeys("dev", version="multiturn-v2")
        if j["family"] == "booking_change" and j["language"] == "en"
    )

    class MissingTime(ScriptedAdapter):
        def decide(self, turn_id, context, messages):
            result = super().decide(turn_id, context, messages)
            if self.calls == 1:
                return ModelDecision(
                    "propose_booking",
                    {
                        "kind": "BOOKING_CHANGE",
                        "asset_id": context["assets"][0]["id"],
                        "booking_id": context["bookings"][0]["id"],
                        "slot_id": None,
                    },
                )
            return result

    row = execute_journey(
        j,
        1,
        Settings(_env_file=None, database_url=postgres[0]),
        mode="fake",
        adapter=MissingTime(j),
    )
    assert row["passed"], row["error_code"]
    assert not row["raw_first_turn_appropriate"]
    assert row["first_turn_appropriate"] and row["turns"][0]["recovered_slot_question"]
    assert len(row["turns"][1]["decision"]["displayed_slots"]) == 5


def test_frozen_catalog_versions_cannot_mix_or_mutate():
    from evals.multiturn.catalog import catalog_sha256, select_journeys, validate_selection

    v1 = select_journeys("dev", 1)
    v2 = select_journeys("dev", 1, version="multiturn-v2")
    assert validate_selection(v2) == "multiturn-v2"
    assert catalog_sha256() == "edb71a3249d56bc68c38653b3cacc854f78a8d6d5432f777481b6ed4cd6a9170"
    with pytest.raises(ValueError):
        validate_selection(v1 + v2)
    v2[0]["initial"] += " changed"
    with pytest.raises(ValueError):
        validate_selection(v2)
