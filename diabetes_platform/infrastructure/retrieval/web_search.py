"""MCP client for public health search; external snippets remain explicitly unreviewed."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.health.concepts import public_search_query


def allowed_url(value, domains):
    try:
        url = urlsplit(value)
        host = (url.hostname or "").lower().rstrip(".")
        if (
            url.scheme != "https"
            or url.username
            or url.password
            or url.port not in {None, 443}
        ):
            return None
        if not any(host == domain or host.endswith("." + domain) for domain in domains):
            return None
        return urlunsplit(("https", url.netloc, url.path, url.query, ""))
    except (ValueError, TypeError):
        return None


def parse_results(payload, domains, limit):
    if isinstance(payload, dict):
        payload = payload.get("pages", payload.get("results", payload.get("data", [])))
    if isinstance(payload, dict):
        payload = payload.get("pages", payload.get("results", []))
    if not isinstance(payload, list):
        raise AppError("联网搜索返回的数据格式不符合契约", 502)
    results, seen = [], set()
    for row in payload:
        if not isinstance(row, dict):
            continue
        url = allowed_url(row.get("url", row.get("link", "")), domains)
        text = row.get("snippet", row.get("content", row.get("summary", "")))
        title = row.get("title", "")
        if (
            not url
            or url in seen
            or not isinstance(text, str)
            or not text.strip()
            or not isinstance(title, str)
        ):
            continue
        seen.add(url)
        results.append(
            {
                "id": "web:" + hashlib.sha256(url.encode()).hexdigest()[:24],
                "title": title[:240],
                "url": url,
                "text": text.strip()[:3000],
                "source_type": "web",
                "review_status": "external_unreviewed",
                "retrieved_at": datetime.now(UTC).isoformat(),
                "strategy": "web",
            }
        )
        if len(results) == limit:
            break
    return results


class MCPWebSearch:
    def __init__(self, settings):
        self.settings = settings
        self.enabled = settings.web_search_enabled

    async def search(self, question):
        if not self.enabled:
            raise AppError("MCP联网搜索尚未启用", 503)
        async with asyncio.timeout(self.settings.web_search_timeout):
            return await self._search(question)

    async def _search(self, question):
        import httpx2
        from mcp import ClientSession
        from mcp.client.sse import sse_client
        from mcp.client.streamable_http import streamable_http_client

        endpoint = urlsplit(self.settings.web_search_url)
        if (
            endpoint.scheme != "https"
            or endpoint.username
            or endpoint.password
            or endpoint.query
            or endpoint.fragment
        ):
            raise AppError("MCP外部搜索端点必须使用不含凭据的HTTPS地址", 503)
        headers = {"Authorization": "Bearer " + self.settings.web_search_api_key}
        sites = " OR ".join(
            "site:" + domain for domain in self.settings.web_search_domains
        )
        query = public_search_query(question) + " (" + sites + ")"
        async with httpx2.AsyncClient(
            headers=headers, timeout=self.settings.web_search_timeout
        ) as client:
            transport = (
                sse_client(self.settings.web_search_url, headers=headers)
                if self.settings.web_search_transport == "sse"
                else streamable_http_client(
                    self.settings.web_search_url, http_client=client
                )
            )
            async with (
                transport as streams,
                ClientSession(streams[0], streams[1]) as session,
            ):
                await session.initialize()
                tools = await session.list_tools()
                if self.settings.web_search_tool not in {
                    tool.name for tool in tools.tools
                }:
                    raise AppError("MCP服务未提供所配置的联网搜索工具", 503)
                result = await session.call_tool(
                    self.settings.web_search_tool,
                    {"query": query, "count": self.settings.web_search_limit},
                )
                if result.is_error:
                    raise AppError("MCP搜索服务拒绝了本次请求", 502)
                text = "".join(
                    block.text
                    for block in result.content
                    if getattr(block, "type", "") == "text"
                )
                if len(text) > 200000:
                    raise AppError("MCP搜索结果超过大小限制", 502)
                return parse_results(
                    json.loads(text),
                    self.settings.web_search_domains,
                    self.settings.web_search_limit,
                )
