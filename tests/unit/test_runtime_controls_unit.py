import asyncio

from serviceflow.api.controls import RuntimeControls
from serviceflow.settings import Settings


def test_capacity_releases_and_account_rate_window(tmp_path):
    clock = [0.0]
    controls = RuntimeControls(
        Settings(
            _env_file=None,
            request_max_inflight=1,
            request_rate_per_minute=2,
            write_pause_file=str(tmp_path / "pause"),
        ),
        clock=lambda: clock[0],
    )
    assert controls.enter("request") is True
    assert controls.enter("request") is False
    controls.leave("request")
    assert controls.enter("request") is True
    controls.leave("request")
    assert controls.allow_identity("hashed-account") is True
    assert controls.allow_identity("hashed-account") is True
    assert controls.allow_identity("hashed-account") is False
    clock[0] = 61
    assert controls.allow_identity("hashed-account") is True


def test_chunked_body_is_bounded_before_downstream(tmp_path):
    from serviceflow.api.controls import OperationalMiddleware

    called = []

    async def downstream(scope, receive, send):
        called.append(True)

    controls = RuntimeControls(
        Settings(_env_file=None, max_request_bytes=1024, write_pause_file=str(tmp_path / "pause"))
    )
    middleware = OperationalMiddleware(downstream, controls=controls)
    messages = iter(
        [
            {"type": "http.request", "body": b"a" * 800, "more_body": True},
            {"type": "http.request", "body": b"b" * 800, "more_body": False},
        ]
    )
    output = []

    async def receive():
        return next(messages)

    async def send(message):
        output.append(message)

    scope = {"type": "http", "method": "POST", "path": "/api/actions", "headers": []}
    asyncio.run(middleware(scope, receive, send))
    assert output[0]["status"] == 413
    assert not called
    assert controls.counts["request"] == 0
