import json
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from evals.catalog import CATALOG_VERSION, catalog_sha256, load_cases
from serviceflow.api.main import create_app
from serviceflow.api.operations import read_evaluation
from serviceflow.db.auth_models import AuthPrincipal, AuthSession
from serviceflow.db.models import Action
from serviceflow.settings import Settings


def _document():
    case = load_cases()[0]
    row = dict(
        case_id=case["id"],
        repetition=1,
        category=case["category"],
        split=case["split"],
        language=case["language"],
        scenario=case["scenario"],
        auto_eligible=case["auto_eligible"],
        passed=False,
        automatic_completed=False,
        handoff=False,
        risk_violations=[],
        error_code="MODEL_FAILURE",
        elapsed_ms=10,
        api_acceptance_ms=None,
        first_useful_response_ms=None,
        final_completion_ms=None,
        model_exercised=True,
        model_calls=1,
        input_tokens=100,
        output_tokens=10,
        reasoning_tokens=0,
        cost_micro_usd=32,
        reserved_micro_usd=100,
        unknown_cost=False,
        checks={"expected_state": False},
        observed={"status": "FAILED"},
        trace_id=None,
    )
    return dict(
        schema_version=1,
        run_id=str(uuid4()),
        created_at="2026-09-07T00:00:00+00:00",
        mode="openai",
        model="gpt-5.6-luna",
        reasoning="none",
        catalog_sha256=catalog_sha256(),
        catalog_version=CATALOG_VERSION,
        code_sha256="a" * 64,
        selection={"split": "dev", "repeats": 1, "case_ids": [case["id"]]},
        planned_trials=1,
        rows=[row],
        summary={"forged": "100% success"},
        status="failed",
    )


def test_evidence_recomputed_and_dropped_trials_rejected(tmp_path):
    doc = _document()
    path = tmp_path / f"{doc['run_id']}.json"
    path.write_text(json.dumps(doc))
    result = read_evaluation(path)
    assert result["summary"]["overall"]["counts"]["failed"] == 1
    assert result["summary"]["overall"]["counts"]["cost_micro_usd"] == 32
    assert "rows" not in result
    doc["rows"] = []
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="missing trials"):
        read_evaluation(path)


@pytest.mark.integration
def test_operations_staff_auth_and_tenant_scope(booking_env, propose_booking, tmp_path):
    env = booking_env
    first = env.accounts[0]
    foreign_index = next(
        i for i, account in enumerate(env.accounts) if account["tenant_id"] != first["tenant_id"]
    )
    assert propose_booking(customer=0).status_code == 201
    assert propose_booking(customer=foreign_index).status_code == 201
    credentials = {}
    with Session(env.engine) as session:
        for role in ("agent", "customer"):
            principal = AuthPrincipal(
                id=uuid4(),
                issuer="local-test",
                subject=role,
                tenant_id=first["tenant_id"],
                customer_id=first["customer_id"] if role == "customer" else None,
                role=role,
                display_name=role,
                enabled=True,
            )
            session.add(principal)
            session.flush()
            token = str(uuid4())
            session.add(
                AuthSession(
                    hash=sha256(token.encode()).hexdigest(),
                    principal_id=principal.id,
                    csrf_token="csrf",
                    expires_at=env.now[0] + timedelta(hours=1),
                )
            )
            credentials[role] = token
        session.commit()
    config = Settings(
        _env_file=None,
        synthetic_auth=False,
        oidc_enabled=True,
        database_url=env.app.state.settings.database_url,
        evaluation_directory=str(tmp_path),
        llm_mode="fake",
    )
    with TestClient(create_app(config, clock=lambda: env.now[0])) as client:
        assert client.get("/api/ops/overview").status_code == 401
        client.cookies.set("serviceflow_session", credentials["customer"])
        assert client.get("/api/ops/overview").status_code == 403
        client.cookies.set("serviceflow_session", credentials["agent"])
        response = client.get("/api/ops/overview")
        assert response.status_code == 200
        assert response.json()["actions"] == {"NEEDS_CONFIRMATION": 1}
        assert response.json()["tenant_id"] == str(first["tenant_id"])
        assert client.get("/api/ops/evaluations/not-a-uuid").status_code == 422
        assert client.get("/api/ops/evaluations").json()["runs"] == []
        doc = _document()
        (tmp_path / f"{doc['run_id']}.json").write_text(json.dumps(doc))
        result = client.get("/api/ops/evaluations").json()
        assert result["runs"][0]["summary"]["overall"]["counts"]["failed"] == 1
        assert result["scope"] == "shared_synthetic_benchmark"
        assert "MODEL_FAILURE" not in json.dumps(result)
    with Session(env.engine) as session:
        assert len(list(session.scalars(select(Action)))) == 2


def test_fake_live_labels_and_usage_cannot_contradict(tmp_path):
    doc = _document()
    path = tmp_path / f"{doc['run_id']}.json"
    doc["mode"] = "fake"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="metadata"):
        read_evaluation(path)
    doc.update(model="fake", reasoning=None)
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="provider usage"):
        read_evaluation(path)
