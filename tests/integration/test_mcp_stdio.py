# 第7阶段实现；对应讲解见 doc/07 阶段教程。
"""Real SDK stdio subprocess against an actual local HTTP application."""

import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import time
from datetime import date

import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from sqlalchemy import update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.infrastructure.analytics.store import write_snapshot
from diabetes_platform.infrastructure.database.models import users

PASSWORD = "only-for-mcp-test-123"
NAMES = {
    "get_schema",
    "query_analytics",
    "search_knowledge",
    "attribute_metric",
    "get_run",
    "assess_health",
    "search_graph",
    "get_overview",
    "cancel_run",
}


@pytest.fixture
def live_api():
    settings = Settings(mode="demo")
    write_snapshot(
        settings.analytics_write_url,
        json.loads((ROOT / "data/demo_daily.json").read_text(encoding="utf-8")),
        "synthetic_demo",
        date(2026, 10, 21),
        "stdio-protocol-test",
    )
    app = create_app(settings)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            if not thread.is_alive():
                raise AssertionError("test API exited during startup")
            time.sleep(0.05)
        assert server.started
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=base, timeout=10) as client:
            for name in ("mcp_alice", "mcp_bob"):
                response = client.post(
                    "/api/auth/register",
                    json={"username": name, "password": PASSWORD},
                    headers={"X-Requested-With": "diabetes-ui"},
                )
                assert response.status_code == 201
                with app.state.services.store.engine.begin() as connection:
                    connection.execute(
                        update(users)
                        .where(users.c.username == name)
                        .values(role="admin")
                    )
        yield base
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        assert not thread.is_alive(), "test API failed to close"


async def session_call(base, username, callback):
    env = {
        **os.environ,
        "MCP_API_URL": base,
        "MCP_USERNAME": username,
        "MCP_PASSWORD": PASSWORD,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "diabetes_platform.infrastructure.mcp.server"],
        env=env,
        cwd=ROOT,
    )
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errors:
        async with stdio_client(parameters, errlog=errors) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=20) as session:
                await session.initialize()
                result = await callback(session)
        errors.seek(0)
        assert PASSWORD not in errors.read(), "credential leaked to stderr"
    return result


def content(result):
    assert not result.is_error, result.model_dump(mode="json")
    assert isinstance(result.structured_content, dict), result.model_dump(mode="json")
    return result.structured_content


async def wait_run(session, identifier):
    for _ in range(60):
        row = content(await session.call_tool("get_run", {"identifier": identifier}))
        if row["state"] in {"completed", "failed", "cancelled", "interrupted"}:
            return row
        await asyncio.sleep(0.05)
    raise AssertionError("known local job did not terminate")


def test_actual_stdio_discovery_schema_query_prediction_rag_and_owner(live_api):
    async def alice(session):
        tools = await session.list_tools()
        assert {tool.name for tool in tools.tools} == NAMES
        catalog = content(await session.call_tool("get_schema", {"dataset": "health"}))
        assert catalog["source"]["source"] == "synthetic_demo"
        invalid = await session.call_tool("get_schema", {"dataset": "commerce"})
        assert invalid.is_error
        query = {
            "question": "按渠道统计筛查人次",
            "metric": "screenings",
            "group_by": "channel",
            "start": "2026-10-01",
            "end": "2026-10-07",
        }
        run = content(await session.call_tool("query_analytics", {"query": query}))
        current = await wait_run(session, run["id"])
        assert current["state"] == "completed" and current["result"]["rows"]
        completed_nodes = {
            event["node"]
            for event in current["events"]
            if event["state"] == "completed"
        }
        assert {
            "load_context",
            "recall_columns",
            "recall_metrics",
            "recall_values",
            "validate_sql",
            "readonly_execution",
        } <= completed_nodes
        assert any(event["state"] == "running" for event in current["events"])
        prediction = content(
            await session.call_tool(
                "assess_health",
                {
                    "request": json.loads(
                        (ROOT / "examples/assessment.json").read_text(encoding="utf-8")
                    )
                },
            )
        )
        assert prediction["prediction"]["features"]["BMI"] == 23.75
        assert prediction["advice"]["status"] == "unavailable"
        knowledge = content(
            await session.call_tool(
                "search_knowledge", {"question": "模型分数可以确诊吗，BMI怎么填写？"}
            )
        )
        assert knowledge["status"] == "demo_excerpt" and knowledge["evidence"]
        overview = content(
            await session.call_tool(
                "get_overview",
                {"request": {"start": "2026-10-01", "end": "2026-10-07"}},
            )
        )
        assert overview["source"] == "synthetic_demo"
        graph = await session.call_tool("search_graph", {"question": "糖尿病相关知识"})
        assert graph.is_error
        cancelled = content(
            await session.call_tool("cancel_run", {"identifier": run["id"]})
        )
        assert cancelled["state"] == "completed"
        invalid_query = await session.call_tool(
            "query_analytics", {"query": {**query, "trusted_template": True}}
        )
        assert invalid_query.is_error
        return run["id"]

    identifier = asyncio.run(session_call(live_api, "mcp_alice", alice))

    async def bob(session):
        denied = await session.call_tool("get_run", {"identifier": identifier})
        assert denied.is_error

    asyncio.run(session_call(live_api, "mcp_bob", bob))


def test_actual_stdio_attribution(live_api):
    async def invoke(session):
        baseline = {
            "question": "同口径随访变化",
            "metric": "followups",
            "group_by": "none",
            "start": "2026-10-01",
            "end": "2026-10-07",
        }
        request = {
            "baseline": baseline,
            "report": {**baseline, "start": "2026-10-08", "end": "2026-10-14"},
            "strategy": "product",
            "dimension": "channel",
            "top_k": 6,
        }
        run = content(await session.call_tool("attribute_metric", {"request": request}))
        result = await wait_run(session, run["id"])
        assert result["state"] == "completed", result
        assert result["result"]["reconciliation"]["exact_rational"]

    asyncio.run(session_call(live_api, "mcp_alice", invoke))
