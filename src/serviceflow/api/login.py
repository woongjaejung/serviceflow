"""OIDC authorization-code login routes; only opaque state is browser-visible."""

from __future__ import annotations

import hmac
from base64 import urlsafe_b64encode
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from serviceflow.adapters.oidc import OidcClient, OidcValidationError
from serviceflow.api.auth import DatabaseSession, get_now
from serviceflow.db.auth_models import AuthPrincipal, AuthSession, LoginAttempt

router = APIRouter(prefix="/api/auth", tags=["authentication"])
_SESSION_COOKIE = "serviceflow_session"
_BROWSER_COOKIE = "serviceflow_browser"


def _digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def _cookie_security(request: Request) -> bool:
    return bool(request.app.state.settings.public_origin.startswith("https://"))


def _require_oidc(request: Request) -> None:
    if not request.app.state.settings.oidc_enabled:
        raise HTTPException(
            404, {"code": "OIDC_DISABLED", "message": "OIDC 로그인이 설정되지 않았습니다."}
        )


def _set_cookie(
    response: Response, name: str, value: str, request: Request, *, max_age: int
) -> None:
    response.set_cookie(
        name,
        value,
        httponly=True,
        secure=_cookie_security(request),
        samesite="lax",
        max_age=max_age,
        path="/",
    )


@router.get("/session")
def session_status(request: Request, session: DatabaseSession) -> dict[str, Any]:
    settings = request.app.state.settings
    if settings.synthetic_auth:
        return {"mode": "synthetic", "authenticated": False}
    if not settings.oidc_enabled:
        return {"mode": "disabled", "authenticated": False}
    raw = request.cookies.get(_SESSION_COOKIE)
    record = session.get(AuthSession, _digest(raw)) if raw and len(raw) <= 256 else None
    now = get_now(request)
    principal = (
        session.get(AuthPrincipal, record.principal_id)
        if record and record.expires_at > now
        else None
    )
    if principal is None or not principal.enabled:
        return {"mode": "oidc", "authenticated": False}
    assert record is not None
    return {
        "mode": "oidc",
        "authenticated": True,
        "user": {
            "id": str(principal.id),
            "subject": principal.subject,
            "role": principal.role,
            "display_name": principal.display_name,
            "tenant_id": str(principal.tenant_id),
            "customer_id": str(principal.customer_id) if principal.customer_id else None,
        },
        "csrf_token": record.csrf_token,
    }


@router.get("/login")
def login(request: Request, session: DatabaseSession) -> RedirectResponse:
    _require_oidc(request)
    settings = request.app.state.settings
    browser = request.cookies.get(_BROWSER_COOKIE) or token_urlsafe(32)
    state, verifier, nonce = token_urlsafe(32), token_urlsafe(64), token_urlsafe(32)
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    now = get_now(request)
    session.add(
        LoginAttempt(
            hash=_digest(state),
            browser_hash=_digest(browser),
            nonce=nonce,
            verifier=verifier,
            expires_at=now + timedelta(minutes=10),
        )
    )
    session.commit()
    query = urlencode(
        {
            "response_type": "code",
            "client_id": settings.oidc_client_id,
            "redirect_uri": settings.oidc_redirect_uri,
            "scope": "openid",
            "prompt": "login",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    response = RedirectResponse(f"{settings.oidc_authorization_endpoint}?{query}", status_code=303)
    _set_cookie(response, _BROWSER_COOKIE, browser, request, max_age=600)
    return response


@router.get("/callback")
def callback(code: str, state: str, request: Request, session: DatabaseSession) -> RedirectResponse:
    _require_oidc(request)
    if len(code) > 4096 or len(state) > 256:
        raise HTTPException(
            400, {"code": "INVALID_LOGIN", "message": "로그인 응답이 유효하지 않습니다."}
        )
    browser = request.cookies.get(_BROWSER_COOKIE)
    attempt = session.scalar(
        select(LoginAttempt)
        .where(LoginAttempt.hash == _digest(state))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    now = get_now(request)
    if (
        browser is None
        or attempt is None
        or attempt.browser_hash != _digest(browser)
        or attempt.expires_at <= now
        or attempt.consumed_at is not None
    ):
        raise HTTPException(
            400,
            {"code": "INVALID_LOGIN", "message": "로그인 시도가 만료되었거나 이미 사용되었습니다."},
        )
    attempt.consumed_at = now
    session.commit()
    try:
        with OidcClient(request.app.state.settings) as client:
            claims = client.validate_id_token(
                client.exchange_code(code, attempt.verifier), expected_nonce=attempt.nonce
            )
    except OidcValidationError as exc:
        raise HTTPException(
            401, {"code": "INVALID_LOGIN", "message": "로그인 증명을 확인할 수 없습니다."}
        ) from exc
    principal = session.scalar(
        select(AuthPrincipal).where(
            AuthPrincipal.issuer == claims["iss"], AuthPrincipal.subject == claims["sub"]
        )
    )
    if principal is None or not principal.enabled:
        raise HTTPException(
            403,
            {
                "code": "UNREGISTERED_IDENTITY",
                "message": "등록되지 않았거나 비활성화된 계정입니다.",
            },
        )
    previous = request.cookies.get(_SESSION_COOKIE)
    if previous and len(previous) <= 256:
        old_session = session.get(AuthSession, _digest(previous))
        if old_session is not None:
            session.delete(old_session)
    raw_session, csrf = token_urlsafe(48), token_urlsafe(32)
    session.add(
        AuthSession(
            hash=_digest(raw_session),
            principal_id=principal.id,
            csrf_token=csrf,
            expires_at=now + timedelta(seconds=request.app.state.settings.session_ttl_seconds),
        )
    )
    session.commit()
    response = RedirectResponse(request.app.state.settings.public_origin + "/", status_code=303)
    _set_cookie(
        response,
        _SESSION_COOKIE,
        raw_session,
        request,
        max_age=request.app.state.settings.session_ttl_seconds,
    )
    return response


@router.post("/logout", status_code=204)
def logout(request: Request, session: DatabaseSession) -> Response:
    _require_oidc(request)
    raw = request.cookies.get(_SESSION_COOKIE)
    csrf = request.headers.get("X-CSRF-Token")
    if (
        request.headers.get("origin") != request.app.state.settings.public_origin
        or not raw
        or len(raw) > 256
    ):
        raise HTTPException(
            403, {"code": "CSRF_FAILED", "message": "요청 출처를 확인할 수 없습니다."}
        )
    record = session.get(AuthSession, _digest(raw))
    if record is None or csrf is None or not hmac.compare_digest(record.csrf_token, csrf):
        raise HTTPException(
            403, {"code": "CSRF_FAILED", "message": "요청 출처를 확인할 수 없습니다."}
        )
    session.delete(record)
    session.commit()
    response = Response(status_code=204)
    response.delete_cookie(_SESSION_COOKIE, path="/")
    return response
