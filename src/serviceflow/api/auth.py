"""Local synthetic credentials resolved through server-owned membership rows."""

import hmac
from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from typing import Annotated, cast

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from serviceflow.api.controls import rate_identity
from serviceflow.db.auth_models import AuthPrincipal, AuthSession
from serviceflow.db.models import Membership
from serviceflow.db.session import get_session
from serviceflow.domain.contracts import Actor

DatabaseSession = Annotated[Session, Depends(get_session)]


def current_member(
    request: Request,
    session: DatabaseSession,
    authorization: Annotated[str | None, Header()] = None,
) -> Membership:
    if not request.app.state.settings.synthetic_auth:
        raise HTTPException(401, {"code": "UNAUTHENTICATED", "message": "로그인이 필요합니다."})
    if authorization is None or not authorization.startswith("Bearer "):
        raise HTTPException(
            401, {"code": "UNAUTHENTICATED", "message": "합성 계정을 선택해 주세요."}
        )
    token = authorization.removeprefix("Bearer ")
    if not token or len(token) > 256:
        raise HTTPException(
            401, {"code": "UNAUTHENTICATED", "message": "유효하지 않은 합성 계정입니다."}
        )
    member = session.scalar(
        select(Membership).where(Membership.token_hash == sha256(token.encode()).hexdigest())
    )
    if member is None:
        raise HTTPException(
            401, {"code": "UNAUTHENTICATED", "message": "유효하지 않은 합성 계정입니다."}
        )
    rate_identity(request, f"customer:{member.tenant_id}:{member.customer_id}")
    return member


def current_synthetic_actor(member: Membership) -> Actor:
    return Actor(tenant_id=member.tenant_id, customer_id=member.customer_id)


def current_oidc_principal(request: Request, session: DatabaseSession) -> AuthPrincipal:
    settings = request.app.state.settings
    raw_session = request.cookies.get("serviceflow_session")
    if not settings.oidc_enabled or not raw_session or len(raw_session) > 256:
        raise HTTPException(401, {"code": "UNAUTHENTICATED", "message": "로그인이 필요합니다."})
    current = get_now(request)
    session_record = session.get(AuthSession, sha256(raw_session.encode()).hexdigest())
    if session_record is None or session_record.expires_at <= current:
        raise HTTPException(401, {"code": "UNAUTHENTICATED", "message": "세션이 만료되었습니다."})
    principal = session.get(AuthPrincipal, session_record.principal_id)
    if principal is None or not principal.enabled:
        raise HTTPException(401, {"code": "UNAUTHENTICATED", "message": "로그인이 필요합니다."})
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        csrf = request.headers.get("X-CSRF-Token")
        origin = request.headers.get("origin")
        if (
            origin != settings.public_origin
            or csrf is None
            or not hmac.compare_digest(session_record.csrf_token, csrf)
        ):
            raise HTTPException(
                403,
                {"code": "CSRF_FAILED", "message": "요청 출처를 확인할 수 없습니다."},
            )
    rate_identity(request, f"principal:{principal.id}")
    return principal


def current_oidc_actor(
    principal: Annotated[AuthPrincipal, Depends(current_oidc_principal)],
) -> Actor:
    if principal.role != "customer" or principal.customer_id is None:
        raise HTTPException(403, {"code": "FORBIDDEN", "message": "고객 계정이 필요합니다."})
    return Actor(tenant_id=principal.tenant_id, customer_id=principal.customer_id)


def current_authenticated_member(
    request: Request,
    session: DatabaseSession,
    authorization: Annotated[str | None, Header()] = None,
) -> Membership | AuthPrincipal:
    if request.app.state.settings.synthetic_auth:
        return current_member(request, session, authorization)
    principal = current_oidc_principal(request, session)
    if principal.role != "customer" or principal.customer_id is None:
        raise HTTPException(403, {"code": "FORBIDDEN", "message": "고객 계정이 필요합니다."})
    return principal


AuthenticatedMember = Annotated[Membership | AuthPrincipal, Depends(current_authenticated_member)]


def current_any_actor(
    request: Request,
    session: DatabaseSession,
    authorization: Annotated[str | None, Header()] = None,
) -> Actor:
    if request.app.state.settings.synthetic_auth:
        return current_synthetic_actor(current_member(request, session, authorization))
    return current_oidc_actor(current_oidc_principal(request, session))


CurrentActor = Annotated[Actor, Depends(current_any_actor)]


def current_staff(
    principal: Annotated[AuthPrincipal, Depends(current_oidc_principal)],
) -> AuthPrincipal:
    if principal.role != "agent":
        raise HTTPException(403, {"code": "FORBIDDEN", "message": "상담원 계정이 필요합니다."})
    return principal


CurrentStaff = Annotated[AuthPrincipal, Depends(current_staff)]


def get_now(request: Request) -> datetime:
    return cast(Callable[[], datetime], request.app.state.clock)()


CurrentTime = Annotated[datetime, Depends(get_now)]
