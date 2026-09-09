import json

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

from serviceflow import telemetry


def test_spans_export_only_allowlisted_fields_and_propagate(tmp_path, monkeypatch):
    target = tmp_path / "spans.jsonl"
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(telemetry.LocalExporter(target)))
    monkeypatch.setattr(telemetry, "_PROVIDER", provider)
    with telemetry.span("api.request", authorization="secret", action_id="private text"):
        parent = telemetry.traceparent()
        first_trace = telemetry.trace_id()
    with pytest.raises(RuntimeError), telemetry.span("worker.dispatch", parent=parent, attempt=2):
        assert telemetry.trace_id() == first_trace
        raise RuntimeError("secret exception payload")
    data = target.read_text()
    assert "secret" not in data and "private" not in data
    rows = [json.loads(line) for line in data.splitlines()]
    assert rows[1]["parent_span_id"] == rows[0]["span_id"]
    assert rows[1]["attributes"] == {"attempt": 2, "failed": True}
    assert "events" not in data


def test_export_failure_cannot_break_business_transaction(tmp_path, monkeypatch):
    target = tmp_path / "directory"
    target.mkdir()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(telemetry.LocalExporter(target)))
    monkeypatch.setattr(telemetry, "_PROVIDER", provider)
    with telemetry.span("action.confirm"):
        result = "approved"
    assert result == "approved"
