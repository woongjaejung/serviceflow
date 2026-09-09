"""HTTP boundary for the staff-only handoff queue."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from serviceflow.api.auth import CurrentStaff, DatabaseSession
from serviceflow.domain import handoffs

router = APIRouter(prefix="/api/staff/handoffs", tags=["staff handoffs"])


class ClaimInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int


class ResolveInput(ClaimInput):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


@router.get("")
def list_handoffs(session: DatabaseSession, staff: CurrentStaff) -> list[dict[str, Any]]:
    return [
        handoffs.case_view(session, staff, case, detail=False)
        for case in handoffs.list_cases(session, staff)
    ]


@router.get("/{case_id}")
def handoff_detail(case_id: UUID, session: DatabaseSession, staff: CurrentStaff) -> dict[str, Any]:
    return handoffs.case_view(
        session, staff, handoffs.get_case(session, staff, case_id), detail=True
    )


@router.post("/{case_id}/claim")
def claim_handoff(
    case_id: UUID,
    payload: ClaimInput,
    session: DatabaseSession,
    staff: CurrentStaff,
    request: Request,
) -> dict[str, Any]:
    case = handoffs.claim(session, staff, case_id, payload.version, request.app.state.clock)
    result = handoffs.case_view(session, staff, case, detail=True)
    session.commit()
    return result


@router.post("/{case_id}/resolve")
def resolve_handoff(
    case_id: UUID,
    payload: ResolveInput,
    session: DatabaseSession,
    staff: CurrentStaff,
    request: Request,
) -> dict[str, Any]:
    case = handoffs.resolve(
        session, staff, case_id, payload.version, payload.note, request.app.state.clock
    )
    result = handoffs.case_view(session, staff, case, detail=True)
    session.commit()
    return result
