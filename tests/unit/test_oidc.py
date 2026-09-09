from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from serviceflow.adapters.oidc import OidcClient, OidcValidationError
from serviceflow.settings import Settings


def _settings() -> Settings:
    return Settings(
        synthetic_auth=False,
        oidc_enabled=True,
        oidc_issuer="https://issuer.example/realms/serviceflow",
        oidc_authorization_endpoint="https://issuer.example/auth",
        oidc_token_endpoint="https://issuer.example/token",
        oidc_jwks_uri="https://issuer.example/certs",
        oidc_redirect_uri="https://app.example/api/auth/callback",
        public_origin="https://app.example",
        _env_file=None,
    )


def _signed_token(private_key, *, overrides=None) -> str:
    now = datetime.now(UTC)
    claims = {
        "iss": "https://issuer.example/realms/serviceflow",
        "aud": "serviceflow-web",
        "azp": "serviceflow-web",
        "sub": str(uuid4()),
        "nonce": "expected-nonce",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    claims.update(overrides or {})
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "test-key"})


def _client(public_key) -> OidcClient:
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(public_key, as_dict=True)
    jwk.update({"kid": "test-key", "use": "sig", "alg": "RS256"})
    transport = httpx.MockTransport(
        lambda request: (
            httpx.Response(200, json={"keys": [jwk]})
            if request.url.path == "/certs"
            else httpx.Response(404)
        )
    )
    return OidcClient(_settings(), transport=transport)


def test_validates_actually_signed_rs256_id_token_from_jwks():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = _client(private_key.public_key()).validate_id_token(
        _signed_token(private_key), expected_nonce="expected-nonce"
    )
    assert claims["aud"] == "serviceflow-web"


@pytest.mark.parametrize("overrides", [{"nonce": "wrong"}, {"azp": "other-client"}])
def test_rejects_signed_token_with_invalid_bound_claim(overrides):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(OidcValidationError):
        _client(private_key.public_key()).validate_id_token(
            _signed_token(private_key, overrides=overrides), expected_nonce="expected-nonce"
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"iss": "https://other.invalid"},
        {"aud": "other-client"},
        {"exp": 1},
        {"iat": 9999999999},
        {"sub": ""},
    ],
)
def test_rejects_issuer_audience_expiry_future_issue_and_empty_subject(overrides):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with _client(private_key.public_key()) as client, pytest.raises(OidcValidationError):
        client.validate_id_token(
            _signed_token(private_key, overrides=overrides), expected_nonce="expected-nonce"
        )


def test_rejects_wrong_signature_unsigned_and_missing_required_claim():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = _signed_token(private_key)
    claims = jwt.decode(token, options={"verify_signature": False})
    del claims["exp"]
    tokens = [
        _signed_token(attacker_key),
        jwt.encode(claims, key="", algorithm="none", headers={"kid": "test-key"}),
        jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "test-key"}),
        jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "unknown"}),
    ]
    with _client(private_key.public_key()) as client:
        for value in tokens:
            with pytest.raises(OidcValidationError):
                client.validate_id_token(value, expected_nonce="expected-nonce")


def test_provider_body_size_and_failed_http_are_bounded():
    for response in [httpx.Response(200, content=b"x" * (256 * 1024 + 1)), httpx.Response(503)]:
        with OidcClient(
            _settings(), transport=httpx.MockTransport(lambda _, reply=response: reply)
        ) as client:
            with pytest.raises(OidcValidationError):
                client.exchange_code("code", "verifier")
