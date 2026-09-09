"""Bounded single-process admission controls; no request contents are retained."""

import asyncio
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from serviceflow.settings import Settings

Kind = Literal["request", "model"]


class RuntimeControls:
    def __init__(self, settings: Settings, *, clock: Callable[[], float] = time.monotonic):
        self.settings = settings
        self.clock = clock
        self.lock = threading.Lock()
        self.counts: dict[Kind, int] = {"request": 0, "model": 0}
        self.windows: OrderedDict[str, deque[float]] = OrderedDict()

    @property
    def paused(self) -> bool:
        # Permission/IO errors fail closed instead of silently enabling writes.
        try:
            return Path(self.settings.write_pause_file).exists()
        except OSError:
            return True

    def enter(self, kind: Kind) -> bool:
        limit = (
            self.settings.request_max_inflight
            if kind == "request"
            else self.settings.model_max_inflight
        )
        with self.lock:
            if self.counts[kind] >= limit:
                return False
            self.counts[kind] += 1
            return True

    def leave(self, kind: Kind) -> None:
        with self.lock:
            self.counts[kind] -= 1

    def allow_identity(self, identity: str) -> bool:
        key = sha256(identity.encode()).hexdigest()
        now = self.clock()
        with self.lock:
            window = self.windows.get(key)
            if window is None:
                if len(self.windows) >= 4096:
                    oldest, oldest_window = next(iter(self.windows.items()))
                    if oldest_window and oldest_window[-1] > now - 60:
                        return False  # Do not evict an active account to bypass its quota.
                    self.windows.pop(oldest)
                window = deque()
                self.windows[key] = window
            while window and window[0] <= now - 60:
                window.popleft()
            self.windows.move_to_end(key)
            if len(window) >= self.settings.request_rate_per_minute:
                return False
            window.append(now)
            return True

    def snapshot(self) -> dict[str, str | int | bool]:
        with self.lock:
            return {
                "scope": "single_process",
                "writes_paused": self.paused,
                "request_max_inflight": self.settings.request_max_inflight,
                "model_max_inflight": self.settings.model_max_inflight,
                "request_rate_per_minute": self.settings.request_rate_per_minute,
                "requests_inflight": self.counts["request"],
                "models_inflight": self.counts["model"],
            }


def rate_identity(request: Request, identity: str) -> None:
    if request.url.path.startswith("/api/auth/") or getattr(request.state, "rate_checked", False):
        return
    if not request.app.state.controls.allow_identity(identity):
        raise HTTPException(
            429,
            {"code": "RATE_LIMIT", "message": "요청이 많습니다. 잠시 후 다시 시도해 주세요."},
            headers={"Retry-After": "60"},
        )
    request.state.rate_checked = True


class OperationalMiddleware:
    def __init__(self, app: ASGIApp, controls: RuntimeControls):
        self.app, self.controls = app, controls

    async def reject(
        self, scope: Scope, receive: Receive, send: Send, status: int, code: str
    ) -> None:
        response = JSONResponse(
            {
                "detail": {
                    "code": code,
                    "message": {
                        "WRITE_PAUSED": (
                            "점검 중에는 새 변경 요청을 처리하지 않습니다. "
                            "기존 기록은 조회할 수 있습니다."
                        ),
                        "CAPACITY_LIMIT": "처리 중인 요청이 많습니다. 잠시 후 다시 시도해 주세요.",
                        "BODY_TOO_LARGE": "요청 내용이 너무 큽니다.",
                        "BODY_TIMEOUT": "요청 전송 시간이 초과되었습니다.",
                    }[code],
                }
            },
            status_code=status,
            headers={"Cache-Control": "no-store", "Retry-After": "5"},
        )
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or not scope.get("path", "").startswith("/api/")
            or scope.get("path", "").startswith("/api/auth/")
        ):
            await self.app(scope, receive, send)
            return
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"} and self.controls.paused:
            await self.reject(scope, receive, send, 503, "WRITE_PAUSED")
            return
        if not self.controls.enter("request"):
            await self.reject(scope, receive, send, 429, "CAPACITY_LIMIT")
            return
        try:
            body = bytearray()
            try:
                async with asyncio.timeout(5):
                    while True:
                        message = await receive()
                        if message["type"] == "http.disconnect":
                            return
                        body.extend(message.get("body", b""))
                        if len(body) > self.controls.settings.max_request_bytes:
                            await self.reject(scope, receive, send, 413, "BODY_TOO_LARGE")
                            return
                        if not message.get("more_body", False):
                            break
            except TimeoutError:
                await self.reject(scope, receive, send, 408, "BODY_TIMEOUT")
                return
            delivered = False

            async def replay() -> Message:
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()

            await self.app(scope, replay, send)
        finally:
            self.controls.leave("request")
