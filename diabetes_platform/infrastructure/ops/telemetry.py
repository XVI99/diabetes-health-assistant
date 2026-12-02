# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Bounded, process-local telemetry without request bodies, cookies or credentials."""

import logging
import time
from collections import Counter
from uuid import UUID, uuid4

from fastapi.responses import JSONResponse

from diabetes_platform.core.request_context import request_id

logger = logging.getLogger("diabetes_requests")


class Telemetry:
    def __init__(self):
        self.active = 0
        self.total = 0
        self.statuses = Counter()
        self.total_seconds = 0.0
        self.auth_attempts = {}

    def admit(self, path, client):
        if self.active >= 32:
            return False
        if path not in {"/api/auth/login", "/api/auth/register"}:
            return True
        now = time.monotonic()
        self.auth_attempts = {
            key: row for key, row in self.auth_attempts.items() if now - row[0] < 60
        }
        if client not in self.auth_attempts and len(self.auth_attempts) >= 1024:
            return False
        started, count = self.auth_attempts.get(client, (now, 0))
        if count >= 20:
            return False
        self.auth_attempts[client] = (started, count + 1)
        return True

    def snapshot(self):
        return {
            "scope": "single_process_since_start",
            "active_http": self.active,
            "http_total": self.total,
            "statuses": dict(self.statuses),
            "http_mean_seconds": self.total_seconds / self.total if self.total else 0,
        }


class OperationsMiddleware:
    def __init__(self, app, telemetry):
        self.app, self.telemetry = app, telemetry

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        try:
            trace = str(UUID(headers.get(b"x-request-id", b"").decode("ascii")))
        except (ValueError, UnicodeError):
            trace = str(uuid4())
        path = scope["path"]
        context_token = request_id.set(trace)
        started = time.monotonic()
        status = 500
        sent = False
        admitted = self.telemetry.admit(path, (scope.get("client") or ("unknown",))[0])
        if admitted:
            self.telemetry.active += 1

        async def traced(message):
            nonlocal status, sent
            if message["type"] == "http.response.start":
                status = message["status"]
                sent = True
                message["headers"] = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"x-request-id"
                ] + [(b"x-request-id", trace.encode())]
            await send(message)

        try:
            if not admitted:
                await JSONResponse(
                    {"error": "请求过多，请稍后再试"},
                    status_code=429,
                    headers={"Retry-After": "60"},
                )(scope, receive, traced)
            else:
                await self.app(scope, receive, traced)
        except Exception as error:
            logger.error(
                "request_failed trace=%s class=%s", trace, type(error).__name__
            )
            if not sent:
                await JSONResponse(
                    {"error": "服务异常，请凭追踪号联系维护人员"}, status_code=500
                )(scope, receive, traced)
            else:
                raise
        finally:
            elapsed = time.monotonic() - started
            if admitted:
                self.telemetry.active -= 1
            self.telemetry.total += 1
            self.telemetry.statuses[str(status)] += 1
            self.telemetry.total_seconds += elapsed
            logger.info(
                "trace=%s method=%s path=%s status=%d duration_ms=%d",
                trace,
                scope["method"],
                path,
                status,
                int(elapsed * 1000),
            )
            request_id.reset(context_token)
