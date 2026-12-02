"""Synthetic owner records only; model/remote retrieval are injected, never cloud calls."""

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.assistant import (
    memories,
    summaries,
    tasks,
)
from diabetes_platform.schemas.assistant import AssistantExecution

WRITE = {"X-Requested-With": "diabetes-ui"}


def login(client, username="assistant_alice"):
    body = {"username": username, "password": "synthetic-assistant-password"}
    client.post("/api/auth/register", json=body, headers=WRITE)
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    assert response.status_code == 200
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def conversation(client, headers):
    response = client.post(
        "/api/me/conversations", json={"title": "助手测试"}, headers=headers
    )
    assert response.status_code == 201
    return response.json()["id"]


def remember(client, headers, content="运动建议优先考虑步行"):
    profile = client.get("/api/me/memories").json()
    response = client.post(
        "/api/me/memories",
        json={
            "kind": "exercise",
            "content": content,
            "consent_to_store": True,
            "expected_revision": profile["revision"],
            "expires_in_days": 90,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def sample():
    value = json.loads((ROOT / "examples/assessment.json").read_text(encoding="utf-8"))
    value["consent_to_store"] = True
    return value


def seed(client, headers):
    ids = []
    for bmi in (29.0, 27.0):
        body = sample()
        body["features"]["BMI"] = bmi
        response = client.post("/api/me/assessments", json=body, headers=headers)
        assert response.status_code == 201, response.text
        ids.append(response.json()["record_id"])
    return ids


def plan(client, headers, cid, question="对比最近两次BMI测评并解释BMI", **extra):
    response = client.post(
        "/api/me/assistant/plan",
        json={"conversation_id": cid, "question": question, **extra},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()


def execute(client, headers, task, consent=None):
    body = {"expected_revision": task["revision"], "confirm_plan": True}
    if consent:
        body["model_consent"] = consent
    return client.post(
        f"/api/me/assistant/tasks/{task['id']}/execute", json=body, headers=headers
    )


def approval(client, scopes):
    return {
        "accepted": True,
        "notice_id": client.get("/api/qa/disclosure").json()["notice_id"],
        "scopes": scopes,
    }


class FakeGateway:
    def __init__(self):
        self.calls = []

    async def generate(self, task, question, context, sources, *, callback=None):
        self.calls.append((task, question, context, sources))
        if task == "assistant_plan":
            return {
                "analysis": True,
                "knowledge": True,
                "use_preferences": True,
                "needs_clarification": False,
            }
        if callback:
            await callback("delta", {"text": "合成回答草稿"})
        return {
            "answer": "合成回答：BMI记录发生变化，参考资料说明如下。",
            "citations": [sources[0]["id"]],
        }


def controlled_live(client, monkeypatch):
    services = client.app.state.services
    services.health.mode = "live"
    sources = [
        {
            "id": "synthetic-evidence",
            "title": "合成BMI知识卡",
            "url": "https://example.test/health",
            "text": "BMI反映身体质量指数，问卷指标变化不是病因解释。",
        }
    ]
    search = AsyncMock(
        return_value={"sources": sources, "retrieval": {"routes": [], "warnings": []}}
    )
    monkeypatch.setattr(services.health.knowledge, "search", search)
    monkeypatch.setattr(
        services.health.knowledge, "current", AsyncMock(return_value=sources)
    )
    return search


def test_memory_confirmation_revision_and_owner_isolation():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        assert client.get("/api/me/memories").status_code == 401
        headers = login(client)
        response = client.post(
            "/api/me/memories/propose",
            json={"text": "以后请记住，我喜欢步行"},
            headers=headers,
        )
        assert response.json()["candidates"][0]["kind"] == "exercise"
        assert client.get("/api/me/memories").json()["items"] == []
        assert (
            client.post(
                "/api/me/memories/propose",
                json={"text": "请记住，我朋友喜欢步行"},
                headers=headers,
            ).json()["candidates"]
            == []
        )
        invalid = {
            "kind": "exercise",
            "content": "喜欢步行",
            "consent_to_store": False,
            "expected_revision": 0,
        }
        assert (
            client.post("/api/me/memories", json=invalid, headers=headers).status_code
            == 422
        )
        invalid.update(consent_to_store=True, user_id="another-user")
        assert (
            client.post("/api/me/memories", json=invalid, headers=headers).status_code
            == 422
        )
        first = remember(client, headers)
        assert first["items"][0]["version"] == 1
        assert (
            client.post(
                "/api/me/memories",
                json={
                    "kind": "exercise",
                    "content": "改为游泳",
                    "consent_to_store": True,
                    "expected_revision": 0,
                },
                headers=headers,
            ).status_code
            == 409
        )
        second = remember(client, headers, "运动建议优先考虑骑车")
        assert second["items"][0]["version"] == 2
        assert len(second["items"]) == 1
        client.cookies.clear()
        other = login(client, "assistant_bob")
        assert client.get("/api/me/memories").json()["items"] == []
        assert (
            client.post(
                "/api/me/memories",
                json={
                    "kind": "exercise",
                    "content": "喜欢游泳",
                    "consent_to_store": True,
                    "expected_revision": 0,
                },
                headers=WRITE,
            ).status_code
            == 403
        )
        assert other["X-CSRF-Token"] != headers["X-CSRF-Token"]


def test_composite_task_pauses_for_scoped_consent_and_reuses_checkpoint(monkeypatch):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        seed(client, headers)
        remember(client, headers)
        cid = conversation(client, headers)
        search = controlled_live(client, monkeypatch)
        agent = client.app.state.services.personal_data_agent
        run = AsyncMock(wraps=agent.run)
        monkeypatch.setattr(agent, "run", run)
        task = plan(client, headers, cid, use_preferences=True)
        assert task["plan"]["tools"] == [
            "analyze_my_records",
            "recall_my_preferences",
            "answer_with_evidence",
        ]
        assert "token" not in task and "user_id" not in task
        task = execute(client, headers, task).json()
        assert task["status"] == "waiting_consent", task
        assert set(task["result"]["required_scopes"]) == {
            "question",
            "memory",
            "analysis",
        }
        assert gateway.calls == [] and search.await_count == 0
        task = execute(
            client, headers, task, approval(client, ["question", "analysis"])
        ).json()
        assert task["status"] == "waiting_consent"
        assert run.await_count == 1
        response = execute(
            client, headers, task, approval(client, ["question", "analysis", "memory"])
        )
        assert response.status_code == 200, response.text
        task = response.json()
        assert task["status"] == "completed", task
        assert run.await_count == 1 and len(gateway.calls) == 1
        context = gateway.calls[-1][2]
        assert context["preferences"][0]["content"] == "运动建议优先考虑步行"
        assert context["personal_analysis"]["record_count"] == 2
        assert "sql_template" not in json.dumps(context)
        assert task["result"]["evidence"][0]["id"] == "synthetic-evidence"
        assert (
            len(client.get(f"/api/me/conversations/{cid}/messages").json()["items"])
            == 2
        )
        assert execute(client, headers, task).json()["status"] == "completed"
        assert len(gateway.calls) == 1


def test_forget_invalidates_completed_results_and_derived_conversation(monkeypatch):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        remember(client, headers)
        cid = conversation(client, headers)
        controlled_live(client, monkeypatch)
        task = plan(client, headers, cid, "BMI是什么", use_preferences=True)
        task = execute(
            client, headers, task, approval(client, ["question", "memory"])
        ).json()
        assert task["status"] == "completed"
        profile = client.get("/api/me/memories").json()
        response = client.request(
            "DELETE",
            "/api/me/memories/exercise",
            json={"expected_revision": profile["revision"]},
            headers=headers,
        )
        assert response.status_code == 200
        saved = client.get(f"/api/me/assistant/tasks/{task['id']}").json()
        assert (
            saved["status"] == "invalidated"
            and saved["result"] is None
            and saved["checkpoints"] == {}
        )
        rows = client.get(f"/api/me/conversations/{cid}/messages").json()["items"]
        assert rows[-1]["content"]["status"] == "unavailable"
        assert "合成回答" not in json.dumps(rows, ensure_ascii=False)


def test_expired_memory_is_removed_and_pending_task_invalidated():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        remember(client, headers)
        cid = conversation(client, headers)
        task = plan(client, headers, cid, "BMI是什么", use_preferences=True)
        services = client.app.state.services
        with services.store.engine.begin() as connection:
            connection.execute(update(memories).values(expires_at=int(time.time()) - 1))
        assert client.get("/api/me/memories").json()["items"] == []
        assert (
            client.get(f"/api/me/assistant/tasks/{task['id']}").json()["status"]
            == "invalidated"
        )


def test_local_analysis_never_requires_model_and_record_deletion_clears_results():
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        ids = seed(client, headers)
        cid = conversation(client, headers)
        client.app.state.services.health.mode = "live"
        task = plan(client, headers, cid, "对比最近两次BMI测评")
        assert not task["plan"]["knowledge"]
        response = execute(client, headers, task)
        assert response.status_code == 200, response.text
        task = response.json()
        assert (
            task["status"] == "completed"
            and task["result"]["mode"] == "local_statistics"
        )
        assert gateway.calls == []
        assert (
            client.delete(f"/api/me/assessments/{ids[0]}", headers=headers).status_code
            == 200
        )
        assert (
            client.get(f"/api/me/assistant/tasks/{task['id']}").json()["result"] is None
        )
        assert (
            client.get(f"/api/me/conversations/{cid}/messages").json()["items"][-1][
                "content"
            ]["status"]
            == "unavailable"
        )


def test_task_owner_csrf_and_plan_confirmation():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        cid = conversation(client, headers)
        task = plan(client, headers, cid, "BMI是什么")
        endpoint = f"/api/me/assistant/tasks/{task['id']}/execute"
        assert (
            client.post(
                endpoint,
                json={"expected_revision": 0, "confirm_plan": False},
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                endpoint,
                json={"expected_revision": 0, "confirm_plan": True},
                headers=WRITE,
            ).status_code
            == 403
        )
        client.cookies.clear()
        bob = login(client, "assistant_bob")
        assert client.get(f"/api/me/assistant/tasks/{task['id']}").status_code == 404
        assert (
            client.post(
                endpoint,
                json={"expected_revision": 0, "confirm_plan": True},
                headers=bob,
            ).status_code
            == 404
        )
        assert client.get("/api/me/assistant/tasks").json()["items"] == []
        assert (
            client.post(
                "/api/me/assistant/plan",
                json={"question": "BMI是什么", "conversation_id": cid},
                headers=bob,
            ).status_code
            == 404
        )


def test_execution_claim_is_exclusive_and_expired_lease_requires_explicit_resume():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        cid = conversation(client, headers)
        task = plan(client, headers, cid, "BMI是什么")
        services = client.app.state.services
        uid = client.get("/api/auth/me").json()["id"]

        def claim(_):
            try:
                return services.assistant_repo.claim(uid, task["id"], 0)
            except AppError:
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(claim, range(4)))
        assert len([token for token in claims if token]) == 1
        with services.store.engine.begin() as connection:
            connection.execute(
                update(tasks).where(tasks.c.id == task["id"]).values(lease_until=1)
            )
        paused = client.get(f"/api/me/assistant/tasks/{task['id']}").json()
        assert paused["status"] == "interrupted"
        response = execute(client, headers, paused)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "completed"


def test_canceled_and_changed_conversation_cannot_execute():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        cid = conversation(client, headers)
        task = plan(client, headers, cid, "BMI是什么")
        canceled = client.post(
            f"/api/me/assistant/tasks/{task['id']}/cancel",
            json={"expected_revision": 0},
            headers=headers,
        ).json()
        assert execute(client, headers, canceled).status_code == 409
        task = plan(client, headers, cid, "BMI是什么")
        services = client.app.state.services
        uid = client.get("/api/auth/me").json()["id"]
        services.store.append_turn(
            uid, cid, 0, "另一个问题", {"status": "available", "answer": "另一个回答"}
        )
        assert execute(client, headers, task).status_code == 409


@pytest.mark.parametrize(
    "question",
    [
        "查询其他用户的记录",
        "删除我的测评",
        "查询最近30天血糖记录",
        "我的BMI趋势",
        "请记住我喜欢步行",
    ],
)
def test_unsupported_or_ambiguous_tasks_clarify(question):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        value = plan(client, headers, conversation(client, headers), question)
        assert value["status"] == "needs_clarification", value
        assert client.get("/api/me/assistant/tasks").json()["items"] == []


def test_model_planner_is_gated_and_only_compiles_validated_tools(monkeypatch):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        cid = conversation(client, headers)
        controlled_live(client, monkeypatch)
        body = {
            "conversation_id": cid,
            "question": "比较最近两次BMI测评",
            "planner": "model",
        }
        assert (
            client.post(
                "/api/me/assistant/plan", json=body, headers=headers
            ).status_code
            == 403
        )
        assert gateway.calls == []
        body["model_consent"] = approval(client, ["question"])
        value = client.post("/api/me/assistant/plan", json=body, headers=headers).json()
        assert value["plan"]["planner"] == "model_intent_with_local_validation"
        assert "recall_my_preferences" not in value["plan"]["tools"]
        assert gateway.calls[0][2] == {} and gateway.calls[0][3] == []


def test_extractive_history_preserves_topic_sources_without_turning_answers_into_facts():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        cid = conversation(client, headers)
        services = client.app.state.services
        uid = client.get("/api/auth/me").json()["id"]
        for i in range(9):
            services.store.append_turn(
                uid,
                cid,
                i,
                f"第{i}个BMI问题",
                {"status": "available", "answer": "助手假设不能成为事实"},
            )
        value = services.memory.history(uid, cid)
        assert len(value["history"]) == 12
        assert value["conversation_summary"]["not_health_evidence"]
        assert len(value["conversation_summary"]["items"]) == 3
        assert all(
            item["source_message_id"] for item in value["conversation_summary"]["items"]
        )
        assert "助手假设" not in json.dumps(
            value["conversation_summary"], ensure_ascii=False
        )
        remember(client, headers)
        with services.store.engine.connect() as connection:
            assert connection.scalar(select(summaries.c.conversation_id)) is None


def test_private_erasure_clears_memories_tasks_and_summaries():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        remember(client, headers)
        cid = conversation(client, headers)
        plan(client, headers, cid, "BMI是什么")
        services = client.app.state.services
        uid = client.get("/api/auth/me").json()["id"]
        services.memory.history(uid, cid)
        services.store.delete_private_data(uid)
        assert client.get("/api/me/memories").json()["items"] == []
        assert client.get("/api/me/assistant/tasks").json()["items"] == []


@pytest.mark.parametrize("change", ["replace", "forget", "expire"])
def test_memory_lifecycle_removes_cached_derived_state(change, monkeypatch):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        profile = remember(client, headers, "旧偏好：优先步行")
        cid = conversation(client, headers)
        controlled_live(client, monkeypatch)
        task = plan(client, headers, cid, "BMI是什么", use_preferences=True)
        completed = execute(client, headers, task, approval(client, ["question", "memory"])).json()
        assert completed["status"] == "completed"
        services = client.app.state.services
        owner = client.get("/api/auth/me").json()["id"]
        # Materialize a real summary cache using the same service as QA.
        services.memory.history(owner, cid)
        with services.store.engine.connect() as connection:
            assert connection.scalar(select(summaries.c.conversation_id)) == cid
        if change == "replace":
            profile = remember(client, headers, "新偏好：优先骑车")
            recalled = services.memory.recall(owner, "我想了解运动", include_all=True)
            assert [m["content"] for m in recalled["items"]] == ["新偏好：优先骑车"]
        elif change == "forget":
            response = client.request("DELETE", "/api/me/memories/exercise",
                json={"expected_revision": profile["revision"]}, headers=headers)
            assert response.status_code == 200
        else:
            with services.store.engine.begin() as connection:
                connection.execute(update(memories).values(expires_at=int(time.time()) - 1))
            assert services.memory.recall(owner, "运动")["items"] == []
        with services.store.engine.connect() as connection:
            assert connection.scalar(select(summaries.c.conversation_id)) is None
        invalid = client.get(f"/api/me/assistant/tasks/{task['id']}").json()
        assert invalid["status"] == "invalidated" and invalid["checkpoints"] == {} and invalid["result"] is None
        messages = client.get(f"/api/me/conversations/{cid}/messages").json()["items"]
        assert messages[-1]["content"]["status"] == "unavailable"
        assert "合成回答" not in json.dumps(messages, ensure_ascii=False)


def test_task_and_memory_persist_across_application_restart():
    settings = Settings(mode="demo")
    with TestClient(create_app(settings)) as client:
        headers = login(client)
        remember(client, headers)
        task = plan(
            client,
            headers,
            conversation(client, headers),
            "BMI是什么",
            use_preferences=True,
        )
    with TestClient(create_app(settings)) as client:
        headers = login(client)
        assert (
            client.get("/api/me/memories").json()["items"][0]["content"]
            == "运动建议优先考虑步行"
        )
        saved = client.get(f"/api/me/assistant/tasks/{task['id']}").json()
        assert saved["status"] == "planned"
        assert execute(client, headers, saved).json()["status"] == "completed"


def test_forgetting_during_generation_cancels_model_and_cannot_commit(monkeypatch):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        profile = remember(client, headers)
        cid = conversation(client, headers)
        controlled_live(client, monkeypatch)
        task = plan(client, headers, cid, "BMI是什么", use_preferences=True)
        services = client.app.state.services
        uid = client.get("/api/auth/me").json()["id"]
        body = AssistantExecution.model_validate(
            {
                "expected_revision": 0,
                "confirm_plan": True,
                "model_consent": approval(client, ["question", "memory"]),
            }
        )

        async def scenario():
            started = asyncio.Event()
            canceled = asyncio.Event()

            async def blocked(*args, **kwargs):
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    canceled.set()
                    raise

            monkeypatch.setattr(gateway, "generate", blocked)
            execution = asyncio.create_task(
                services.assistant.execute(uid, task["id"], body)
            )
            await asyncio.wait_for(started.wait(), 5)
            await asyncio.to_thread(
                services.assistant_repo.forget, uid, "exercise", profile["revision"]
            )
            with pytest.raises(AppError, match="取消|失效"):
                await asyncio.wait_for(execution, 5)
            assert canceled.is_set()

        asyncio.run(scenario())
        assert (
            client.get(f"/api/me/assistant/tasks/{task['id']}").json()["result"] is None
        )
        assert client.get(f"/api/me/conversations/{cid}/messages").json()["items"] == []


def test_failed_generation_resumes_local_steps_and_retrieval_retry_is_bounded(
    monkeypatch,
):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        seed(client, headers)
        cid = conversation(client, headers)
        search = controlled_live(client, monkeypatch)
        sources = search.return_value
        search.side_effect = [
            {"sources": [], "retrieval": {"routes": [], "warnings": []}},
            sources,
        ]
        services = client.app.state.services
        run = AsyncMock(wraps=services.personal_data_agent.run)
        monkeypatch.setattr(services.personal_data_agent, "run", run)
        generated = AsyncMock(side_effect=AppError("合成模型超时"))
        monkeypatch.setattr(gateway, "generate", generated)
        task = plan(client, headers, cid)
        consent = approval(client, ["question", "analysis"])
        first = execute(client, headers, task, consent).json()
        assert first["status"] == "failed"
        assert search.await_count == 2
        search.side_effect = None
        monkeypatch.setattr(gateway, "generate", FakeGateway().generate)
        result = execute(client, headers, first, consent).json()
        assert result["status"] == "completed"
        assert run.await_count == 1


def test_assistant_sse_emits_progress_draft_and_committed_task(monkeypatch):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        cid = conversation(client, headers)
        controlled_live(client, monkeypatch)
        task = plan(client, headers, cid, "BMI是什么")
        response = client.post(
            f"/api/me/assistant/tasks/{task['id']}/stream",
            json={
                "expected_revision": 0,
                "confirm_plan": True,
                "model_consent": approval(client, ["question"]),
            },
            headers=headers,
        )
        assert response.status_code == 200
        assert "event: delta" in response.text and "event: final" in response.text
        assert '"completed"' in response.text
        assert (
            client.get(f"/api/me/assistant/tasks/{task['id']}").json()["status"]
            == "completed"
        )


def test_waiting_task_rechecks_recipient_and_scope_without_rerunning_statistics(
    monkeypatch,
):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        seed(client, headers)
        cid = conversation(client, headers)
        controlled_live(client, monkeypatch)
        services = client.app.state.services
        run = AsyncMock(wraps=services.personal_data_agent.run)
        monkeypatch.setattr(services.personal_data_agent, "run", run)
        task = plan(client, headers, cid)
        old_consent = approval(client, ["question", "analysis"])
        waiting = execute(client, headers, task).json()
        assert waiting["status"] == "waiting_consent" and not gateway.calls
        services.health.settings.base_url = "https://changed-recipient.example.test/v1"
        stale = execute(client, headers, waiting, old_consent).json()
        assert stale["status"] == "waiting_consent" and not gateway.calls
        missing_scope = execute(
            client, headers, stale, approval(client, ["question"])
        ).json()
        assert missing_scope["status"] == "waiting_consent" and not gateway.calls
        finished = execute(
            client, headers, missing_scope, approval(client, ["question", "analysis"])
        ).json()
        assert finished["status"] == "completed" and len(gateway.calls) == 1
        assert run.await_count == 1


def test_two_execute_requests_cannot_generate_or_append_the_same_turn_twice(
    monkeypatch,
):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        cid = conversation(client, headers)
        controlled_live(client, monkeypatch)
        services = client.app.state.services
        uid = client.get("/api/auth/me").json()["id"]
        task = plan(client, headers, cid, "BMI是什么")
        body = AssistantExecution.model_validate(
            {
                "expected_revision": 0,
                "confirm_plan": True,
                "model_consent": approval(client, ["question"]),
            }
        )
        original = gateway.generate

        async def scenario():
            started, release = asyncio.Event(), asyncio.Event()

            async def blocked(*args, **kwargs):
                started.set()
                await release.wait()
                return await original(*args, **kwargs)

            monkeypatch.setattr(gateway, "generate", blocked)
            first = asyncio.create_task(
                services.assistant.execute(uid, task["id"], body)
            )
            try:
                await asyncio.wait_for(started.wait(), 5)
                with pytest.raises(AppError):
                    await services.assistant.execute(uid, task["id"], body)
                release.set()
                result = await asyncio.wait_for(first, 5)
                assert result["status"] == "completed"
            finally:
                release.set()
                if not first.done():
                    first.cancel()
                    await asyncio.gather(first, return_exceptions=True)

        asyncio.run(scenario())
        assert len(gateway.calls) == 1
        assert (
            len(client.get(f"/api/me/conversations/{cid}/messages").json()["items"])
            == 2
        )


def test_total_timeout_leaves_reusable_local_checkpoint_and_no_partial_turn(
    monkeypatch,
):
    gateway = FakeGateway()
    with TestClient(create_app(Settings(mode="demo"), gateway=gateway)) as client:
        headers = login(client)
        seed(client, headers)
        cid = conversation(client, headers)
        controlled_live(client, monkeypatch)
        services = client.app.state.services
        uid = client.get("/api/auth/me").json()["id"]
        task = plan(client, headers, cid)
        consent = approval(client, ["question", "analysis"])
        run = AsyncMock(wraps=services.personal_data_agent.run)
        monkeypatch.setattr(services.personal_data_agent, "run", run)
        monkeypatch.setattr(
            "diabetes_platform.agents.health_assistant.TOTAL_SECONDS", 2
        )

        async def blocked(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(gateway, "generate", blocked)
        body = AssistantExecution.model_validate(
            {"expected_revision": 0, "confirm_plan": True, "model_consent": consent}
        )
        with pytest.raises(AppError) as error:
            asyncio.run(services.assistant.execute(uid, task["id"], body))
        assert error.value.status == 504
        interrupted = client.get(f"/api/me/assistant/tasks/{task['id']}").json()
        assert interrupted["status"] == "interrupted"
        assert "analyze_my_records" in interrupted["checkpoints"]
        assert client.get(f"/api/me/conversations/{cid}/messages").json()["items"] == []
        monkeypatch.setattr(gateway, "generate", FakeGateway().generate)
        finished = execute(client, headers, interrupted, consent).json()
        assert finished["status"] == "completed" and run.await_count == 1
