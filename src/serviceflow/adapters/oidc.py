"""Bounded OIDC code exchange and strict RS256 ID-token verification."""

from __future__ import annotations

import json
from typing import Any, cast

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from serviceflow.settings import Settings

_MAX_RESPONSE_BYTES = 256 * 1024


class OidcValidationError(ValueError):
    pass


class OidcClient:
    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.client = httpx.Client(transport=transport, timeout=5.0, follow_redirects=False)

    def _request_json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            with self.client.stream(method, url, **kwargs) as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_RESPONSE_BYTES:
                        raise OidcValidationError("OIDC response exceeds size limit")
            payload = json.loads(body)
        except (httpx.HTTPError, ValueError) as exc:
            raise OidcValidationError("OIDC provider response is invalid") from exc
        if not isinstance(payload, dict):
            raise OidcValidationError("OIDC provider response is invalid")
        return payload

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> OidcClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def exchange_code(self, code: str, verifier: str) -> str:
        payload = self._request_json(
            "POST",
            self.settings.oidc_token_endpoint,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.settings.oidc_redirect_uri,
                "client_id": self.settings.oidc_client_id,
                "code_verifier": verifier,
            },
        )
        token = payload.get("id_token")
        if not isinstance(token, str) or len(token) > 16_384:
            raise OidcValidationError("OIDC provider response is invalid")
        return token

    def validate_id_token(self, token: str, *, expected_nonce: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                raise OidcValidationError("OIDC ID token uses an unsupported signing algorithm")
            jwks = self._request_json("GET", self.settings.oidc_jwks_uri)
            keys = jwks.get("keys")
            if not isinstance(keys, list):
                raise OidcValidationError("OIDC JWKS is invalid")
            key_data = next(
                (key for key in keys if isinstance(key, dict) and key.get("kid") == header["kid"]),
                None,
            )
            if key_data is None:
                raise OidcValidationError("OIDC signing key was not found")
            key = cast(RSAPublicKey, jwt.algorithms.RSAAlgorithm.from_jwk(key_data))
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self.settings.oidc_client_id,
                issuer=self.settings.oidc_issuer,
                options={"require": ["exp", "iat", "sub", "nonce", "azp"]},
            )
        except (jwt.PyJWTError, TypeError, ValueError) as exc:
            if isinstance(exc, OidcValidationError):
                raise
            raise OidcValidationError("OIDC ID token is invalid") from exc
        if (
            claims.get("nonce") != expected_nonce
            or claims.get("azp") != self.settings.oidc_client_id
        ):
            raise OidcValidationError("OIDC ID token is not bound to this login")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise OidcValidationError("OIDC ID token subject is invalid")
        return claims
