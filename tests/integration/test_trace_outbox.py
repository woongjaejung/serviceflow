import json
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from sqlalchemy.orm import Session

from serviceflow import telemetry
from serviceflow.adapters.shipping import HttpShippingAdapter
from serviceflow.db.models import Action
from serviceflow.simulators.shipping import create_app
from serviceflow.worker.jobs import run_once


@pytest.mark.integration
def test_approval_trace_survives_outbox_and_shipping(
    booking_env, queue_replacement, tmp_path, monkeypatch
):
    target = tmp_path / "safe.jsonl"
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(telemetry.LocalExporter(target)))
    monkeypatch.setattr(telemetry, "_PROVIDER", provider)
    env = booking_env
    env.client.get("/api/auth/session?code=secret-auth-code")
    assert not target.exists()
    card = queue_replacement()
    with Session(env.engine) as session:
        action = session.get(Action, UUID(card["id"]))
        assert action.traceparent
        parent = action.traceparent
    with TestClient(create_app(path=tmp_path / "shipping.sqlite3")) as shipping:

        def transport(request):
            assert request.headers["traceparent"]
            response = shipping.request(
                request.method,
                str(request.url),
                content=request.content,
                headers=dict(request.headers),
            )
            return httpx.Response(response.status_code, content=response.content)

        assert run_once(
            env.engine,
            HttpShippingAdapter(transport=httpx.MockTransport(transport)),
            lambda: env.now[0],
        )
    rows = [json.loads(line) for line in target.read_text().splitlines()]
    chain = [row for row in rows if row["trace_id"] == parent.split("-")[1]]
    assert {
        "api.request",
        "action.confirm",
        "worker.dispatch",
        "shipping.request",
        "shipping.receive",
    } <= {row["name"] for row in chain}
    worker = next(row for row in chain if row["name"] == "worker.dispatch")
    assert worker["parent_span_id"] == parent.split("-")[2]
    assert "secret" not in target.read_text() and "demo-home" not in target.read_text()
