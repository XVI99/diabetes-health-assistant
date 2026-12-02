# 第7阶段实现；对应讲解见 doc/07 阶段教程。
"""Per-process stdio MCP proxy, authenticated through the same HTTP application."""

import logging
import os
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from diabetes_platform.core.config import Settings

logger = logging.getLogger("diabetes_tools")


class APIProxy:
    def __init__(self):
        self.settings = Settings()
        base = self.settings.mcp_api_url.rstrip("/")
        parsed = urlsplit(base)
        if (
            parsed.username
            or parsed.password
            or parsed.fragment
            or (
                parsed.scheme != "https"
                and not (
                    parsed.scheme == "http"
                    and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                )
            )
        ):
            raise ValueError(
                "MCP_API_URL须为本机HTTP或经过授权的HTTPS地址，不能带用户名密码"
            )
        self.base = base
        self.client = None

    async def __aenter__(self):
        username, password = (
            os.getenv("MCP_USERNAME", ""),
            os.getenv("MCP_PASSWORD", ""),
        )
        if bool(username) != bool(password):
            raise ValueError("MCP用户名和密码应同时配置或同时为空")
        self.client = httpx.AsyncClient(
            base_url=self.base,
            timeout=self.settings.mcp_request_timeout,
            trust_env=False,
            follow_redirects=False,
            headers={"X-Requested-With": "diabetes-ui"},
        )
        self.authenticated = False
        try:
            if username:
                user = await self.call(
                    "/api/auth/login", {"username": username, "password": password}
                )
                self.client.headers["X-CSRF-Token"] = user["csrf"]
                self.authenticated = True
            return self
        except BaseException:
            await self.client.aclose()
            raise

    async def __aexit__(self, *args):
        if self.client is not None:
            if self.authenticated:
                try:
                    await self.client.post("/api/auth/logout", json={}, timeout=2)
                except httpx.HTTPError:
                    pass
            await self.client.aclose()

    async def call(self, path, body=None, method=None):
        if self.client is None:
            raise ToolError("工具客户端尚未启动")
        trace = str(uuid4())
        started = time.monotonic()
        status = "failed"
        try:
            response = await self.client.request(
                method or ("GET" if body is None else "POST"),
                path,
                json=body,
                headers={"X-Request-ID": trace},
                timeout=self.settings.mcp_model_timeout
                if path in {"/api/assessment", "/api/qa"}
                else self.settings.mcp_request_timeout,
            )
            if not response.is_success:
                message = (
                    "业务接口拒绝请求；会话过期请重新启动工具客户端，不自动重发任务"
                )
                try:
                    value = response.json()
                    if isinstance(value.get("error"), str):
                        message = value["error"][:300]
                except (ValueError, AttributeError):
                    pass
                raise ToolError(
                    f"HTTP {response.status_code}：{message}；追踪号{trace}"
                )
            result = response.json()
            status = "completed"
            return {**result, "tool_trace_id": trace}
        except (httpx.HTTPError, ValueError) as error:
            raise ToolError(
                "业务服务连接或返回异常，提交结果可能未知；未自动重发，追踪号" + trace
            ) from error
        finally:
            # Protocol stdout is reserved; log only paths/status/IDs to stderr.
            logger.info(
                "trace=%s path=%s state=%s duration_ms=%d",
                trace,
                path,
                status,
                int((time.monotonic() - started) * 1000),
            )
