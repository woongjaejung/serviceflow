from dataclasses import asdict

import httpx
import pytest

from serviceflow.adapters.shipping import HttpShippingAdapter, ShippingRequest

REQ = ShippingRequest("demo-key", "tenant", "asset", "filter", "demo-home")


def test_lookup_then_accept_and_exact_request_binding():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "status": "ACCEPTED",
                "request": asdict(REQ),
                "external_id": "sim-1",
                "reason": None,
            },
        )

    adapter = HttpShippingAdapter(transport=httpx.MockTransport(handler))
    assert adapter.lookup(REQ).status == "ACCEPTED"
    assert adapter.submit(REQ).external_id == "sim-1"


@pytest.mark.parametrize("mode", ["timeout", "500", "mismatch", "large", "invalid", "empty_id"])
def test_ambiguous_transport_and_invalid_results_never_mean_failure(mode):
    def handler(request):
        if mode == "timeout":
            raise httpx.ReadTimeout("secret provider body")
        if mode == "500":
            return httpx.Response(500, text="internal problem")
        if mode == "large":
            return httpx.Response(200, content=b"x" * 65537)
        if mode == "invalid":
            return httpx.Response(200, text="not-json")
        body = {"status": "ACCEPTED", "request": asdict(REQ), "external_id": "sim-1"}
        if mode == "mismatch":
            body["request"]["asset_id"] = "foreign"
        if mode == "empty_id":
            body["external_id"] = ""
        return httpx.Response(200, json=body)

    result = HttpShippingAdapter(transport=httpx.MockTransport(handler)).submit(REQ)
    assert result.status == "UNKNOWN"
    assert "secret" not in str(result)


def test_only_lookup_404_is_not_found_and_409_is_unknown():
    adapter = HttpShippingAdapter(transport=httpx.MockTransport(lambda req: httpx.Response(404)))
    assert adapter.lookup(REQ).status == "NOT_FOUND"
    assert adapter.submit(REQ).status == "UNKNOWN"
    conflict = HttpShippingAdapter(transport=httpx.MockTransport(lambda req: httpx.Response(409)))
    assert conflict.submit(REQ).status == "UNKNOWN"


@pytest.mark.parametrize(
    "url",
    [
        "https://external.invalid",
        "http://localhost.evil:8010",
        "http://user:pass@localhost:8010",
        "http://127.0.0.1:8010/path",
    ],
)
def test_nonlocal_or_ambiguous_simulator_url_rejected(url):
    with pytest.raises(ValueError):
        HttpShippingAdapter(url)
