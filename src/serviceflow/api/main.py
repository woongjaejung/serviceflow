from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from serviceflow import telemetry
from serviceflow.adapters.llm import build_adapter
from serviceflow.api import (
    actions,
    conversations,
    handoffs,
    health,
    login,
    model_status,
    operations,
    records,
    replacements,
)
from serviceflow.api.controls import OperationalMiddleware, RuntimeControls
from serviceflow.db.session import build_engine
from serviceflow.domain.contracts import DomainError
from serviceflow.settings import Settings


def create_app(
    settings: Settings | None = None, *, clock: Callable[[], datetime] | None = None
) -> FastAPI:
    config = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if config.telemetry_enabled:
            telemetry.configure(config.telemetry_directory)
        app.state.engine = build_engine(config)
        app.state.llm = build_adapter(config, app.state.engine)
        try:
            yield
        finally:
            app.state.engine.dispose()

    app = FastAPI(title="ServiceFlow", version="0.1.0", lifespan=lifespan)
    app.state.controls = RuntimeControls(config)
    app.add_middleware(OperationalMiddleware, controls=app.state.controls)

    @app.middleware("http")
    async def protect_api_responses(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path.startswith("/api/") and not request.url.path.startswith("/api/auth/"):
            with telemetry.span("api.request") as current:
                response = await call_next(request)
                current.set_attribute("http.status_code", response.status_code)
        else:
            response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app.state.settings = config
    app.state.clock = clock if clock is not None else lambda: datetime.now(UTC)
    app.include_router(health.router)
    app.include_router(login.router)
    app.include_router(handoffs.router)
    app.include_router(operations.router)
    if config.synthetic_auth:
        app.include_router(records.router)
    if config.synthetic_auth or config.oidc_enabled:
        app.include_router(actions.router)
        app.include_router(conversations.router)
        app.include_router(model_status.router)
        app.include_router(replacements.router)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {"detail": {"code": "INVALID_REQUEST", "message": "요청 항목과 형식을 확인해 주세요."}},
            status_code=422,
        )

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            {"detail": {"code": exc.code, "message": exc.message}}, status_code=exc.status_code
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_unavailable(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        # Never echo database errors, SQL parameters, or credentials to callers.
        return JSONResponse(
            {
                "detail": {
                    "code": "DATABASE_UNAVAILABLE",
                    "message": "데이터베이스에 연결할 수 없습니다.",
                }
            },
            status_code=503,
        )

    return app
