# 第7阶段实现；对应讲解见 doc/07 阶段教程。
import asyncio
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from starlette.websockets import WebSocketDisconnect

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.domain.runtime.service import RunService
from diabetes_platform.infrastructure.analytics.store import write_snapshot
from diabetes_platform.infrastructure.database.models import users
from diabetes_platform.infrastructure.runtime.store import RunStore

WRITE = {"X-Requested-With": "diabetes-ui"}


def settings_with_data():
    settings = Settings(mode="demo")
    settings.allowed_origins.add("http://testserver")
    write_snapshot(
        settings.analytics_write_url,
        json.loads((ROOT / "data/demo_daily.json").read_text(encoding="utf-8")),
        "synthetic_demo",
        date(2026, 10, 21),
        "runtime-test-data",
    )
    return settings


def login(client, name="runtime_alice"):
    client.cookies.clear()
    body = {"username": name, "password": "only-for-tests-123"}
    client.post("/api/auth/register", json=body, headers=WRITE)
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(
            update(users).where(users.c.username == name).values(role="admin")
        )
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def body():
    return {
        "kind": "query",
        "request": {
            "question": "按渠道统计筛查人次",
            "metric": "screenings",
            "group_by": "channel",
            "start": "2026-10-01",
            "end": "2026-10-07",
        },
    }


async def join(services, identifier):
    task = services.runs.tasks.get(identifier)
    if task is not None:
        await task


def test_task_real_nodes_owner_sse_and_websocket_auth():
    with TestClient(create_app(settings_with_data())) as client:
        headers = login(client)
        created = client.post("/api/agent/runs", json=body(), headers=headers)
        assert created.status_code == 202, created.text
        identifier = created.json()["id"]
        cookie = client.cookies["diabetes_learn_session"]
        client.portal.call(join, client.app.state.services, identifier)
        current = client.get("/api/agent/runs/" + identifier).json()
        assert current["state"] == "completed", current
        completed = [
            event["node"]
            for event in current["events"]
            if event["state"] == "completed"
        ]
        assert completed[0] == "load_context" and completed[-1] == "readonly_execution"
        assert {
            "recall_columns",
            "recall_metrics",
            "recall_values",
            "validate_sql",
        } <= set(completed)
        assert any(event["state"] == "running" for event in current["events"])
        stream = client.get("/api/agent/runs/" + identifier + "/events")
        assert "event: state" in stream.text and "completed" in stream.text
        with client.websocket_connect(
            "/api/agent/runs/" + identifier + "/ws",
            headers={"origin": "http://testserver"},
        ) as websocket:
            websocket.send_json({"csrf": headers["X-CSRF-Token"]})
            assert websocket.receive_json()["run"]["state"] == "completed"
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/api/agent/runs/" + identifier + "/ws",
                headers={"origin": "https://untrusted.example"},
            ):
                pass
        bob = login(client, "runtime_bob")
        assert client.get("/api/agent/runs/" + identifier).status_code == 404
        assert (
            client.get("/api/agent/runs/" + identifier + "/events").status_code == 404
        )
        assert (
            client.post(
                "/api/agent/runs/" + identifier + "/cancel", json={}, headers=bob
            ).status_code
            == 404
        )
        client.cookies.clear()
        client.cookies.set("diabetes_learn_session", cookie)
        assert (
            client.post(
                "/api/agent/runs/" + identifier + "/cancel", json={}, headers=headers
            ).json()["state"]
            == "completed"
        )


def test_cancel_and_state_does_not_persist_model_request_payload():
    with TestClient(create_app(settings_with_data())) as client:
        headers = login(client)

        async def slow(request, on_event):
            await asyncio.Event().wait()

        client.app.state.services.runs.runners["query"] = slow
        identifier = client.post(
            "/api/agent/runs", json=body(), headers=headers
        ).json()["id"]
        result = client.post(
            "/api/agent/runs/" + identifier + "/cancel", json={}, headers=headers
        )
        assert result.status_code == 200 and result.json()["state"] == "cancelled"
        records = client.portal.call(client.app.state.services.run_store.records)
        assert "request" not in records[0] and records[0]["result"] is None


def test_redis_adapter_contract_and_restart_marks_interrupted_without_replay():
    class ControlledRedis:
        def __init__(self):
            self.values = {}
            self.ttl = {}

        async def set(self, key, value, ex):
            self.values[key] = value
            self.ttl[key] = ex

        async def get(self, key):
            return self.values.get(key)

        async def mget(self, keys):
            return [self.values.get(key) for key in keys]

        async def scan_iter(self, match, count):
            for key in list(self.values):
                yield key

        async def delete(self, key):
            self.values.pop(key, None)

        async def ping(self):
            return True

        async def aclose(self):
            pass

    class NoReplay:
        async def run_tracked(self, *args):
            raise AssertionError("不能在重启时重新提交模型")

    async def run():
        store = RunStore(Settings(mode="demo"))
        store.redis = ControlledRedis()
        await store.put(
            {"id": "job", "owner_id": "owner", "state": "running", "updated_at": 1}
        )
        assert next(iter(store.redis.ttl.values())) == 900
        service = RunService(store, NoReplay(), NoReplay())
        await service.start()
        assert (await service.get("owner", "job"))["state"] == "interrupted"
        await service.close()

    asyncio.run(run())
