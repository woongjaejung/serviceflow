"""Bounded local simulator transport. Ambiguous responses never authorize a refund."""

import json
import time
from dataclasses import asdict, dataclass
from typing import Literal, Protocol
from urllib.parse import quote, urlsplit

import httpx

from serviceflow.telemetry import span, traceparent


@dataclass(frozen=True)
class ShippingRequest:
    key: str
    tenant_id: str
    asset_id: str
    part: str
    destination: str


@dataclass(frozen=True)
class ShippingResult:
    status: Literal["ACCEPTED", "REJECTED", "NOT_FOUND", "UNKNOWN"]
    external_id: str | None = None
    reason: str | None = None


class ShippingAdapter(Protocol):
    def lookup(self, request: ShippingRequest) -> ShippingResult: ...
    def submit(self, request: ShippingRequest) -> ShippingResult: ...


def validate_base_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Shipping simulator must be a plain local HTTP origin")
    return value.rstrip("/")


class HttpShippingAdapter:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8010",
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = validate_base_url(base_url)
        self.transport = transport

    def lookup(self, request: ShippingRequest) -> ShippingResult:
        with span("shipping.request"):
            return self._request("GET", request)

    def submit(self, request: ShippingRequest) -> ShippingResult:
        with span("shipping.request"):
            return self._request("POST", request)

    def _request(self, method: str, request: ShippingRequest) -> ShippingResult:
        started = time.monotonic()
        path = "/requests" if method == "POST" else "/requests/" + quote(request.key, safe="")
        try:
            with httpx.Client(
                base_url=self.base_url, timeout=3, trust_env=False, transport=self.transport
            ) as client:
                with client.stream(
                    method,
                    path,
                    headers={"traceparent": parent} if (parent := traceparent()) else {},
                    params={"tenant_id": request.tenant_id} if method == "GET" else None,
                    json=asdict(request) if method == "POST" else None,
                ) as response:
                    if method == "GET" and response.status_code == 404:
                        return ShippingResult("NOT_FOUND")
                    if response.status_code != 200:
                        return ShippingResult("UNKNOWN", reason=f"http_{response.status_code}")
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > 65536 or time.monotonic() - started > 3:
                            return ShippingResult("UNKNOWN", reason="response_limit")
            body = json.loads(data)
            if not isinstance(body, dict) or body.get("request") != asdict(request):
                return ShippingResult("UNKNOWN", reason="response_mismatch")
            if body.get("status") == "REJECTED":
                return ShippingResult("REJECTED", reason="provider_rejected")
            external_id = body.get("external_id")
            if (
                body.get("status") == "ACCEPTED"
                and isinstance(external_id, str)
                and 0 < len(external_id) <= 200
            ):
                return ShippingResult("ACCEPTED", external_id=external_id)
            return ShippingResult("UNKNOWN", reason="invalid_result")
        except (httpx.HTTPError, ValueError):
            return ShippingResult("UNKNOWN", reason="transport_or_decode_error")
