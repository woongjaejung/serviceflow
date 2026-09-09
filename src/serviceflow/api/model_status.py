from typing import Any

from fastapi import APIRouter, Request

from serviceflow.adapters.budget import budget_status
from serviceflow.api.auth import CurrentActor

router = APIRouter(prefix="/api/llm", tags=["model usage"])


@router.get("/status")
def status(request: Request, actor: CurrentActor) -> dict[str, Any]:
    return budget_status(request.app.state.engine, request.app.state.settings)
