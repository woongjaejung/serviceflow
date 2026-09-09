"""Real RSA tokens through the full callback, persistent sessions, and role boundary."""

from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Barrier
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from serviceflow.adapters.oidc import OidcClient
from serviceflow.api.main import create_app
from serviceflow.db.auth_models import AuthPrincipal, AuthSession, LoginAttempt
from serviceflow.db.seed import seed_demo
from serviceflow.settings import Settings


@pytest.fixture
def login_env(migrated_postgres, monkeypatch):
    from types import SimpleNamespace

    url, engine, _ = migrated_postgres
    now = datetime.now(UTC)
    config = Settings(
        database_url=url,
        synthetic_auth=False,
        oidc_enabled=True,
        public_origin="https://app.example",
        oidc_redirect_uri="https://app.example/api/auth/callback",
        _env_file=None,
    )
    with Session(engine) as session:
        accounts = seed_demo(session, now)
        member = AuthPrincipal(
            issuer=config.oidc_issuer,
            subject="customer-subject",
            tenant_id=accounts[0]["tenant_id"],
            customer_id=accounts[0]["customer_id"],
            role="customer",
            display_name="Customer",
        )
        session.add(member)
        session.commit()
        principal_id = member.id
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk.update({"kid": "local-key", "use": "sig", "alg": "RS256"})
    env = SimpleNamespace(
        now=[now],
        settings=config,
        engine=engine,
        accounts=accounts,
        principal_id=principal_id,
        nonce="",
        verifier="",
        exchanges=0,
        subject="customer-subject",
    )

    def provider(request):
        if request.method == "GET":
            return httpx.Response(200, json={"keys": [jwk]})
        form = parse_qs(request.content.decode())
        assert form["code_verifier"] == [env.verifier]
        env.exchanges += 1
        token = jwt.encode(
            {
                "iss": config.oidc_issuer,
                "aud": config.oidc_client_id,
                "azp": config.oidc_client_id,
                "sub": env.subject,
                "nonce": env.nonce,
                "iat": now,
                "exp": now + timedelta(minutes=5),
                "role": "agent",
                "tenant_id": str(uuid4()),
            },
            key,
            algorithm="RS256",
            headers={"kid": "local-key"},
        )
        return httpx.Response(200, json={"id_token": token})

    monkeypatch.setattr(
        "serviceflow.api.login.OidcClient",
        lambda settings: OidcClient(settings, transport=httpx.MockTransport(provider)),
    )
    app = create_app(config, clock=lambda: env.now[0])
    with TestClient(app, base_url="https://app.example") as client:
        env.client, env.app = client, app
        yield env


def start(env):
    response = env.client.get("/api/auth/login", follow_redirects=False)
    assert response.status_code == 303
    query = parse_qs(urlparse(response.headers["location"]).query)
    state = query["state"][0]
    with Session(env.engine) as session:
        attempt = session.get(LoginAttempt, sha256(state.encode()).hexdigest())
        env.nonce, env.verifier = attempt.nonce, attempt.verifier
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] == [
        urlsafe_b64encode(sha256(env.verifier.encode()).digest()).rstrip(b"=").decode()
    ]
    return {"state": state, "code": "fixture-code"}


def test_full_login_claims_do_not_grant_role_session_logout_and_expiry(login_env):
    env = login_env
    query = start(env)
    response = env.client.get("/api/auth/callback", params=query, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "https://app.example/"
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "Secure" in response.headers["set-cookie"]
    assert "SameSite=lax" in response.headers["set-cookie"]
    assert response.headers["cache-control"] == "no-store"
    status = env.client.get("/api/auth/session").json()
    assert status["user"]["role"] == "customer"
    assert status["user"]["tenant_id"] == str(env.accounts[0]["tenant_id"])
    assert env.client.get("/api/me").status_code == 200
    assert env.client.get("/api/assets").status_code == 200
    assert env.client.get("/api/staff/handoffs").status_code == 403
    assert env.client.get("/api/demo/accounts").status_code == 404
    assert env.client.get("/api/dev/records").status_code == 404
    assert env.client.get("/api/auth/callback", params=query).status_code == 400
    assert env.exchanges == 1
    headers = {"Origin": "https://app.example", "X-CSRF-Token": status["csrf_token"]}
    foreign = next(a for a in env.accounts if a["tenant_id"] != env.accounts[0]["tenant_id"])
    assert env.client.get(
        "/api/me", headers={"Authorization": "Bearer " + foreign["token"]}
    ).json()["customer_id"] == str(env.accounts[0]["customer_id"])
    raw = env.client.cookies.get("serviceflow_session")
    assert env.client.post("/api/auth/logout", headers=headers).status_code == 204
    env.client.cookies.set("serviceflow_session", raw)
    assert env.client.get("/api/assets").status_code == 401
    query = start(env)
    assert (
        env.client.get("/api/auth/callback", params=query, follow_redirects=False).status_code
        == 303
    )
    env.now[0] += timedelta(seconds=env.settings.session_ttl_seconds)
    assert env.client.get("/api/assets").status_code == 401


def test_callback_browser_binding_unregistered_subject_and_expired_state(login_env):
    env = login_env
    query = start(env)
    browser = env.client.cookies.get("serviceflow_browser")
    env.client.cookies.clear()
    assert env.client.get("/api/auth/callback", params=query).status_code == 400
    assert env.exchanges == 0
    env.client.cookies.set("serviceflow_browser", browser)
    env.subject = "unregistered"
    assert env.client.get("/api/auth/callback", params=query).status_code == 403
    with Session(env.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuthSession)) == 0
    query = start(env)
    env.now[0] += timedelta(minutes=10)
    assert env.client.get("/api/auth/callback", params=query).status_code == 400


def test_concurrent_callback_consumes_login_attempt_only_once(login_env):
    env = login_env
    query = start(env)
    browser = env.client.cookies.get("serviceflow_browser")
    barrier = Barrier(2)

    def callback(_):
        with TestClient(env.app, base_url="https://app.example") as client:
            client.cookies.set("serviceflow_browser", browser)
            barrier.wait()
            return client.get(
                "/api/auth/callback", params=query, follow_redirects=False
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(callback, range(2)))
    assert sorted(codes) == [303, 400]
    assert env.exchanges == 1
    with Session(env.engine) as session:
        assert session.scalar(select(func.count()).select_from(AuthSession)) == 1


def test_successful_relogin_revokes_previous_local_session(login_env):
    env = login_env
    first = start(env)
    assert (
        env.client.get("/api/auth/callback", params=first, follow_redirects=False).status_code
        == 303
    )
    old = env.client.cookies.get("serviceflow_session")
    second = start(env)
    assert (
        env.client.get("/api/auth/callback", params=second, follow_redirects=False).status_code
        == 303
    )
    assert env.client.cookies.get("serviceflow_session") != old
    with TestClient(env.app, base_url="https://app.example") as restarted:
        restarted.cookies.set("serviceflow_session", old)
        assert restarted.get("/api/assets").status_code == 401
        restarted.cookies.set("serviceflow_session", env.client.cookies.get("serviceflow_session"))
        assert restarted.get("/api/assets").status_code == 200
