"""Independent durable fake shipping API; bind only to loopback, never real shipping."""

import json
import os
import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from serviceflow.telemetry import configure, span

Text = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class ShipmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9:_-]{1,200}$")]
    tenant_id: Text
    asset_id: Text
    part: Literal["filter", "motor"]
    destination: Literal["demo-home", "demo-office"]


def create_app(*, path: Path | None = None, mode: str | None = None) -> FastAPI:
    path = path or Path(
        os.environ.get("SERVICEFLOW_SHIPPING_STATE_PATH", ".local/shipping.sqlite3")
    )
    mode = mode or os.environ.get("SERVICEFLOW_SHIPPING_FAULT", "normal")
    if mode not in {"normal", "before_accept_once", "after_accept_once", "reject", "unavailable"}:
        raise ValueError("Unknown synthetic shipping fault mode")
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS receipts (key TEXT PRIMARY KEY, tenant TEXT NOT NULL, "
            "payload TEXT NOT NULL, result TEXT NOT NULL)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS attempts (key TEXT PRIMARY KEY)")
    app = FastAPI(title="ServiceFlow synthetic shipping only")
    configure()

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        with span("shipping.receive", parent=request.headers.get("traceparent")) as current:
            response = await call_next(request)
            current.set_attribute("http.status_code", response.status_code)
            return response

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ready", "service": "synthetic-shipping"}

    @app.get("/requests/{key}")
    def lookup(key: str, tenant_id: str) -> Any:
        if mode == "unavailable":
            return JSONResponse({"detail": "simulated_unavailable"}, status_code=503)
        with sqlite3.connect(path) as db:
            row = db.execute(
                "SELECT result FROM receipts WHERE key=? AND tenant=?", (key, tenant_id)
            ).fetchone()
        if row is None:
            raise HTTPException(404, "not_found")
        return json.loads(row[0])

    @app.post("/requests")
    def submit(request: ShipmentInput) -> Any:
        if mode == "unavailable":
            return JSONResponse({"detail": "simulated_unavailable"}, status_code=503)
        payload = json.dumps(request.model_dump(), sort_keys=True)
        with sqlite3.connect(path, timeout=3) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT payload,result FROM receipts WHERE key=?", (request.key,)
            ).fetchone()
            if existing:
                if existing[0] != payload:
                    raise HTTPException(409, "key_payload_conflict")
                return json.loads(existing[1])
            first = (
                db.execute(
                    "INSERT OR IGNORE INTO attempts(key) VALUES (?)", (request.key,)
                ).rowcount
                == 1
            )
            if mode == "before_accept_once" and first:
                return JSONResponse({"detail": "simulated_before_accept"}, status_code=503)
            result = {
                "request": request.model_dump(),
                "status": "REJECTED" if mode == "reject" else "ACCEPTED",
                "external_id": None if mode == "reject" else f"sim-{uuid4()}",
                "reason": "provider_rejected" if mode == "reject" else None,
            }
            db.execute(
                "INSERT INTO receipts(key,tenant,payload,result) VALUES (?,?,?,?)",
                (request.key, request.tenant_id, payload, json.dumps(result)),
            )
        # Exit/commit occurs before simulating response loss. Lookup after restart sees the receipt.
        if mode == "after_accept_once" and first:
            return JSONResponse({"detail": "simulated_after_accept"}, status_code=503)
        return result

    return app
