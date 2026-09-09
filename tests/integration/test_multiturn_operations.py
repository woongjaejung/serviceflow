"""Authorization and directory behavior for the shared synthetic multi-turn reader."""

from __future__ import annotations

import json
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from serviceflow.api.main import create_app
from serviceflow.db.auth_models import AuthPrincipal, AuthSession
from serviceflow.settings import Settings

EVIDENCE = Path(__file__).parents[1] / "fixtures" / "multiturn"


def _credentials(env):
    tokens = {}
    with Session(env.engine) as session:
        for role in ("agent", "customer"):
            principal = AuthPrincipal(
                id=uuid4(),
                issuer="local-test",
                subject=f"multiturn-{role}",
                tenant_id=env.accounts[0]["tenant_id"],
                customer_id=env.accounts[0]["customer_id"] if role == "customer" else None,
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
            tokens[role] = token
        session.commit()
    return tokens


@pytest.mark.integration
def test_multiturn_evaluations_require_staff_and_never_emit_raw_rows(booking_env, tmp_path: Path):
    """Catches a customer reading shared evidence or raw transcript fields."""
    document = json.loads((EVIDENCE / "v2-scripted-dev.json").read_text(encoding="utf-8"))
    (tmp_path / "v2-scripted-dev.json").write_text(json.dumps(document), encoding="utf-8")
    tokens = _credentials(booking_env)
    config = Settings(
        _env_file=None,
        synthetic_auth=False,
        oidc_enabled=True,
        database_url=booking_env.app.state.settings.database_url,
        multiturn_evaluation_directory=str(tmp_path),
        llm_mode="fake",
    )
    with TestClient(create_app(config, clock=lambda: booking_env.now[0])) as client:
        assert client.get("/api/ops/multiturn-evaluations").status_code == 401
        client.cookies.set("serviceflow_session", tokens["customer"])
        assert client.get("/api/ops/multiturn-evaluations").status_code == 403
        client.cookies.set("serviceflow_session", tokens["agent"])
        response = client.get("/api/ops/multiturn-evaluations")
    assert response.status_code == 200
    body = response.json()
    assert body["scope"] == "shared_synthetic_multiturn_benchmark"
    assert len(body["runs"]) == 1 and body["invalid_files"] == 0
    rendered = json.dumps(body, ensure_ascii=False)
    assert all(
        value not in rendered
        for value in (
            "assistant_text",
            "customer_id",
            "booking_id",
            '"turns"',
            '"observed"',
            '"payload"',
            '"calls"',
        )
    )


@pytest.mark.integration
def test_multiturn_reader_excludes_ambiguous_duplicate_runs(booking_env, tmp_path: Path):
    """Catches silently selecting one of two files with the same run ID."""
    document = json.loads((EVIDENCE / "v2-scripted-dev.json").read_text(encoding="utf-8"))
    for name in ("first.json", "second.json"):
        (tmp_path / name).write_text(json.dumps(document), encoding="utf-8")
    tokens = _credentials(booking_env)
    config = Settings(
        _env_file=None,
        synthetic_auth=False,
        oidc_enabled=True,
        database_url=booking_env.app.state.settings.database_url,
        multiturn_evaluation_directory=str(tmp_path),
        llm_mode="fake",
    )
    with TestClient(create_app(config, clock=lambda: booking_env.now[0])) as client:
        client.cookies.set("serviceflow_session", tokens["agent"])
        body = client.get("/api/ops/multiturn-evaluations").json()
    assert body == {"scope": "shared_synthetic_multiturn_benchmark", "runs": [], "invalid_files": 2}


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["missing", "not_directory", "over_limit"])
def test_directory_failure_or_scan_limit_is_not_an_empty_success(booking_env, tmp_path, kind):
    root = tmp_path / "reports"
    if kind == "not_directory":
        root.write_text("not a directory")
    elif kind == "over_limit":
        root.mkdir()
        for index in range(101):
            (root / f"{index:03}.json").write_text("{}")
    tokens = _credentials(booking_env)
    config = Settings(
        _env_file=None,
        synthetic_auth=False,
        oidc_enabled=True,
        database_url=booking_env.app.state.settings.database_url,
        multiturn_evaluation_directory=str(root),
        llm_mode="fake",
    )
    with TestClient(create_app(config, clock=lambda: booking_env.now[0])) as client:
        client.cookies.set("serviceflow_session", tokens["agent"])
        response = client.get("/api/ops/multiturn-evaluations")
    assert response.status_code == 503
    assert "runs" not in response.json()
