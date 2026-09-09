"""S1 HTTP boundary: authenticated context, validated requests, one commit."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from sqlalchemy import exists, select

from serviceflow.api.auth import (
    AuthenticatedMember,
    CurrentActor,
    CurrentTime,
    DatabaseSession,
)
from serviceflow.db.models import Asset, Booking, Slot
from serviceflow.db.seed import demo_accounts
from serviceflow.domain import actions, policies
from serviceflow.domain.contracts import ActionRequest
from serviceflow.telemetry import span, traceparent

router = APIRouter(prefix="/api", tags=["synthetic customer bookings"])


class ProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["BOOKING_CREATE", "BOOKING_CHANGE", "BOOKING_CANCEL"]
    asset_id: UUID
    slot_id: UUID | None = None
    booking_id: UUID | None = None
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ]

    @model_validator(mode="after")
    def check_kind_fields(self) -> "ProposalInput":
        if self.kind == "BOOKING_CREATE" and (self.slot_id is None or self.booking_id is not None):
            raise ValueError("예약 생성에는 slot_id가 필요하며 booking_id는 사용할 수 없습니다.")
        if self.kind == "BOOKING_CHANGE" and (self.slot_id is None or self.booking_id is None):
            raise ValueError("예약 변경에는 slot_id와 booking_id가 필요합니다.")
        if self.kind == "BOOKING_CANCEL" and (self.booking_id is None or self.slot_id is not None):
            raise ValueError("예약 취소에는 booking_id가 필요하며 slot_id는 사용할 수 없습니다.")
        return self


class ConfirmationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_id: UUID
    payload_hash: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class AssetOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    purchased_at: datetime
    version: int


class SlotOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    starts_at: datetime
    version: int


class BookingOutput(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    asset_id: UUID
    slot_id: UUID
    status: str
    version: int
    asset_name: str
    starts_at: datetime


@router.get("/demo/accounts")
def accounts(session: DatabaseSession, request: Request) -> list[dict[str, Any]]:
    if not request.app.state.settings.synthetic_auth:
        raise HTTPException(404, {"code": "NOT_FOUND", "message": "사용할 수 없는 경로입니다."})
    return demo_accounts(session)


@router.get("/me")
def me(member: AuthenticatedMember) -> dict[str, str]:
    return {
        "subject": member.subject,
        "tenant_id": str(member.tenant_id),
        "customer_id": str(member.customer_id),
    }


@router.get("/assets", response_model=list[AssetOutput])
def assets(session: DatabaseSession, actor: CurrentActor) -> list[Asset]:
    return list(
        session.scalars(
            select(Asset)
            .where(Asset.tenant_id == actor.tenant_id, Asset.customer_id == actor.customer_id)
            .order_by(Asset.name, Asset.id)
        )
    )


@router.get("/slots", response_model=list[SlotOutput])
def slots(session: DatabaseSession, actor: CurrentActor, now: CurrentTime) -> list[Slot]:
    occupied = exists().where(
        Booking.tenant_id == Slot.tenant_id, Booking.slot_id == Slot.id, Booking.status == "ACTIVE"
    )
    return list(
        session.scalars(
            select(Slot)
            .where(Slot.tenant_id == actor.tenant_id, Slot.starts_at > now, ~occupied)
            .order_by(Slot.starts_at, Slot.id)
        )
    )


@router.get("/bookings", response_model=list[BookingOutput])
def bookings(session: DatabaseSession, actor: CurrentActor) -> list[dict[str, Any]]:
    rows = session.execute(
        select(Booking, Asset.name, Slot.starts_at)
        .join(Asset, (Asset.id == Booking.asset_id) & (Asset.tenant_id == Booking.tenant_id))
        .join(Slot, (Slot.id == Booking.slot_id) & (Slot.tenant_id == Booking.tenant_id))
        .where(Booking.tenant_id == actor.tenant_id, Booking.customer_id == actor.customer_id)
        .order_by(Booking.id)
    )
    return [
        {
            "id": booking.id,
            "asset_id": booking.asset_id,
            "slot_id": booking.slot_id,
            "status": booking.status,
            "version": booking.version,
            "asset_name": asset_name,
            "starts_at": starts_at,
        }
        for booking, asset_name, starts_at in rows
    ]


@router.get("/eligibility")
def eligibility(
    session: DatabaseSession,
    actor: CurrentActor,
    now: CurrentTime,
    asset_id: UUID,
    part: Annotated[str, StringConstraints(min_length=1, max_length=100)],
) -> dict[str, Any]:
    return policies.replacement_eligibility(session, actor, asset_id, part, now)


@router.post("/actions", status_code=201)
def propose(
    payload: ProposalInput,
    session: DatabaseSession,
    actor: CurrentActor,
    request: Request,
) -> dict[str, Any]:
    action = actions.propose(
        session,
        actor,
        ActionRequest(
            kind=payload.kind,
            asset_id=payload.asset_id,
            slot_id=payload.slot_id,
            booking_id=payload.booking_id,
        ),
        payload.idempotency_key,
        request.app.state.clock,
        confirmation_ttl_seconds=request.app.state.settings.confirmation_ttl_seconds,
    )
    result = actions.action_view(session, action)
    session.commit()
    return result


@router.get("/actions/{action_id}")
def action_detail(action_id: UUID, session: DatabaseSession, actor: CurrentActor) -> dict[str, Any]:
    return actions.action_view(session, actions.get_action(session, actor, action_id))


@router.post("/actions/{action_id}/confirm")
def confirm(
    action_id: UUID,
    payload: ConfirmationInput,
    session: DatabaseSession,
    actor: CurrentActor,
    request: Request,
) -> dict[str, Any]:
    with span("action.confirm", action_id=str(action_id)):
        action = actions.confirm(
            session,
            actor,
            action_id,
            payload.confirmation_id,
            payload.payload_hash,
            request.app.state.clock,
        )
        if action.traceparent is None:
            action.traceparent = traceparent()
    result = actions.action_view(session, action)
    session.commit()
    return result
