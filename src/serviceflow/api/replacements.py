"""Customer-owned replacement proposals and persisted asynchronous results."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select

from serviceflow.api.auth import CurrentActor, DatabaseSession
from serviceflow.db.models import Asset, Inventory, OutboxJob, ReplacementRecord
from serviceflow.domain import actions, replacements

router = APIRouter(prefix="/api", tags=["synthetic part replacements"])


class ReplacementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asset_id: UUID
    part: Literal["filter", "motor"]
    destination: Literal["demo-home", "demo-office"]
    idempotency_key: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ]


@router.post("/replacements", status_code=201)
def propose(
    payload: ReplacementInput, session: DatabaseSession, actor: CurrentActor, request: Request
) -> dict[str, Any]:
    action = replacements.propose(
        session,
        actor,
        payload.asset_id,
        payload.part,
        payload.destination,
        payload.idempotency_key,
        request.app.state.clock,
        confirmation_ttl_seconds=request.app.state.settings.confirmation_ttl_seconds,
    )
    result = actions.action_view(session, action)
    session.commit()
    return result


@router.get("/replacements")
def list_replacements(session: DatabaseSession, actor: CurrentActor) -> list[dict[str, Any]]:
    rows = session.execute(
        select(ReplacementRecord, Asset.name, OutboxJob)
        .join(
            Asset,
            (Asset.id == ReplacementRecord.asset_id)
            & (Asset.tenant_id == ReplacementRecord.tenant_id)
            & (Asset.customer_id == ReplacementRecord.customer_id),
        )
        .outerjoin(
            OutboxJob,
            (OutboxJob.replacement_id == ReplacementRecord.id)
            & (OutboxJob.tenant_id == ReplacementRecord.tenant_id)
            & (OutboxJob.customer_id == ReplacementRecord.customer_id),
        )
        .where(
            ReplacementRecord.tenant_id == actor.tenant_id,
            ReplacementRecord.customer_id == actor.customer_id,
        )
        .order_by(ReplacementRecord.confirmed_at.desc(), ReplacementRecord.id)
        .limit(50)
    )
    return [
        {**replacements.replacement_view(record, job), "asset_name": name}
        for record, name, job in rows
    ]


@router.get("/inventory")
def inventory(session: DatabaseSession, actor: CurrentActor) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(Inventory).where(Inventory.tenant_id == actor.tenant_id).order_by(Inventory.part)
    )
    return [
        {"part": row.part, "available": row.available, "reserved": row.reserved} for row in rows
    ]
