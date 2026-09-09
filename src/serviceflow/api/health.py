from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from serviceflow.db.models import Base
from serviceflow.db.session import SCHEMA_REVISION

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
def liveness() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/ready")
def readiness(request: Request) -> JSONResponse:
    try:
        with request.app.state.engine.connect() as connection:
            revisions = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalars()
            if set(revisions) != {SCHEMA_REVISION}:
                return unavailable()
            for table in Base.metadata.sorted_tables:
                connection.execute(select(table).limit(0))
    except SQLAlchemyError:
        return unavailable()
    return JSONResponse({"status": "ready", "database": "up"})


def unavailable() -> JSONResponse:
    return JSONResponse({"status": "not_ready", "database": "unavailable"}, status_code=503)
