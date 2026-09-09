from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session


def test_auth_modules_are_importable():
    from serviceflow.api.login import router
    from serviceflow.db.auth_models import AuthPrincipal, AuthSession, LoginAttempt

    assert router.prefix == "/api/auth"
    assert AuthPrincipal.__tablename__ == "auth_principals"
    assert AuthSession.__tablename__ == "auth_sessions"
    assert LoginAttempt.__tablename__ == "login_attempts"


def test_oidc_session_exposes_only_server_membership_and_logout_requires_csrf(migrated_postgres):
    from serviceflow.api.auth import CurrentActor
    from serviceflow.api.login import router
    from serviceflow.db.auth_models import AuthPrincipal, AuthSession
    from serviceflow.db.models import Customer, Tenant
    from serviceflow.settings import Settings

    url, engine, _ = migrated_postgres
    now = datetime(2026, 9, 7, tzinfo=UTC)
    tenant_id, customer_id, principal_id = uuid4(), uuid4(), uuid4()
    raw_session = "opaque-browser-session"
    with Session(engine) as database:
        database.add(Tenant(id=tenant_id, name="tenant"))
        database.flush()
        database.add(Customer(id=customer_id, tenant_id=tenant_id, name="customer"))
        database.flush()
        database.add_all(
            [
                AuthPrincipal(
                    id=principal_id,
                    issuer="https://issuer.example/realms/serviceflow",
                    subject="server-bound-subject",
                    tenant_id=tenant_id,
                    customer_id=customer_id,
                    role="customer",
                    display_name="Customer",
                ),
                AuthSession(
                    hash=sha256(raw_session.encode()).hexdigest(),
                    principal_id=principal_id,
                    csrf_token="csrf-token",
                    expires_at=now + timedelta(hours=1),
                ),
            ]
        )
        database.commit()
    app = FastAPI()
    app.state.engine = engine
    app.state.clock = lambda: now
    app.state.settings = Settings(
        environment="test",
        synthetic_auth=False,
        oidc_enabled=True,
        oidc_issuer="https://issuer.example/realms/serviceflow",
        oidc_authorization_endpoint="https://issuer.example/auth",
        oidc_token_endpoint="https://issuer.example/token",
        oidc_jwks_uri="https://issuer.example/certs",
        oidc_redirect_uri="https://app.example/api/auth/callback",
        public_origin="https://app.example",
        database_url=url,
        _env_file=None,
    )
    from serviceflow.api.controls import RuntimeControls

    app.state.controls = RuntimeControls(app.state.settings)
    app.include_router(router)

    @app.post("/protected")
    def protected(actor: CurrentActor) -> dict[str, str]:
        return {"customer_id": str(actor.customer_id)}

    with TestClient(app) as client:
        client.cookies.set("serviceflow_session", raw_session)
        status = client.get("/api/auth/session")
        assert status.json() == {
            "mode": "oidc",
            "authenticated": True,
            "user": {
                "id": str(principal_id),
                "subject": "server-bound-subject",
                "role": "customer",
                "display_name": "Customer",
                "tenant_id": str(tenant_id),
                "customer_id": str(customer_id),
            },
            "csrf_token": "csrf-token",
        }
        assert client.post("/api/auth/logout").status_code == 403
        assert client.post("/protected").status_code == 403
        assert (
            client.post(
                "/protected",
                headers={"Origin": "https://app.example", "X-CSRF-Token": "csrf-token"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/auth/logout",
                headers={"Origin": "https://app.example", "X-CSRF-Token": "csrf-token"},
            ).status_code
            == 204
        )
        assert client.get("/api/auth/session").json() == {"mode": "oidc", "authenticated": False}
