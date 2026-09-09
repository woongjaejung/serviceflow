"""Manual, allowlisted OpenTelemetry spans; never collect payloads or exceptions."""

import json
import math
import re
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_NAMES = frozenset(
    {
        "api.request",
        "model.decide",
        "action.confirm",
        "worker.dispatch",
        "shipping.request",
        "shipping.receive",
        "eval.case",
    }
)
_NUMERIC = frozenset(
    {"http.status_code", "attempt", "input_tokens", "output_tokens", "cost_micro_usd"}
)
_IDS = frozenset({"action_id", "job_id", "case_id", "run_id"})
_PROVIDER = TracerProvider(shutdown_on_exit=False)
_PATHS: set[Path] = set()
_LOCK = threading.Lock()


def safe_attributes(attributes: Mapping[str, object]) -> dict[str, str | int | float | bool]:
    result: dict[str, str | int | float | bool] = {}
    for key, value in attributes.items():
        if (
            key in _NUMERIC
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        ):
            result[key] = value
        elif (
            key in _IDS
            and isinstance(value, str)
            and re.fullmatch(
                r"(?:[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}|S5-\d{3})", value
            )
        ):
            result[key] = value
        elif key == "failed" and type(value) is bool:
            result[key] = value
    return result


class LocalExporter(SpanExporter):
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            records = []
            for item in spans:
                if item.name not in _NAMES or item.context is None:
                    continue
                records.append(
                    json.dumps(
                        {
                            "name": item.name,
                            "trace_id": f"{item.context.trace_id:032x}",
                            "span_id": f"{item.context.span_id:016x}",
                            "parent_span_id": f"{item.parent.span_id:016x}"
                            if item.parent
                            else None,
                            "start_ns": item.start_time,
                            "end_ns": item.end_time,
                            "attributes": safe_attributes(dict(item.attributes or {})),
                        },
                        separators=(",", ":"),
                    )
                )
            with self.lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as output:
                    for record in records:
                        output.write(record + "\n")
            return SpanExportResult.SUCCESS
        except Exception:
            # Observability must not interrupt an approved business transaction.
            return SpanExportResult.FAILURE


def configure(directory: str = ".local/telemetry") -> None:
    import os

    path = Path(directory).resolve() / f"spans-{os.getpid()}.jsonl"
    with _LOCK:
        if path not in _PATHS:
            _PROVIDER.add_span_processor(SimpleSpanProcessor(LocalExporter(path)))
            _PATHS.add(path)


@contextmanager
def span(name: str, *, parent: str | None = None, **attributes: object) -> Iterator[trace.Span]:
    if name not in _NAMES:
        raise ValueError("unsupported span name")
    context: Context | None = None
    if parent and re.fullmatch(r"00-[a-f0-9]{32}-[a-f0-9]{16}-[a-f0-9]{2}", parent):
        context = TraceContextTextMapPropagator().extract({"traceparent": parent})
    with _PROVIDER.get_tracer("serviceflow").start_as_current_span(
        name,
        context=context,
        attributes=safe_attributes(attributes),
        record_exception=False,
        set_status_on_exception=False,
    ) as current:
        try:
            yield current
        except BaseException:
            current.set_attribute("failed", True)
            raise


def traceparent() -> str | None:
    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier)
    return carrier.get("traceparent")


def trace_id() -> str | None:
    current = trace.get_current_span().get_span_context()
    return f"{current.trace_id:032x}" if current.is_valid else None
