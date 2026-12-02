"""Exercise the real QA graph, LiteLLM stream parser and owner-scoped HTTP routes."""

import json
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.infrastructure.llm.gateway import LLMGateway


def frames(response):
    result = []
    for frame in response.text.split("\n\n"):
        if frame.startswith("event:"):
            event, data = frame.split("\n", 1)
            result.append((event[7:], json.loads(data[6:])))
    return result


def test_clarification_stops_before_retrieval_and_unknown_selection_is_rejected():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        first = client.post("/api/qa/stream", json={"question": "这个指标是什么意思？"})
        events = frames(first)
        assert events[0][0] == "ready" and events[-1][0] == "final"
        result = events[-1][1]
        assert (
            result["status"] == "needs_clarification"
            and result["clarification_options"]
        )
        assert not any(data.get("node") == "vector" for _, data in events)
        selected = client.post(
            "/api/qa", json={"question": "这个指标是什么意思？", "concept_id": "bmi"}
        ).json()
        assert (
            selected["status"] == "demo_excerpt"
            and "BMI" in selected["query"]["rewritten_question"]
        )
        assert (
            client.post(
                "/api/qa/stream", json={"question": "问题", "concept_id": "invented"}
            ).status_code
            == 422
        )


def test_real_stream_parsing_emits_deltas_before_final_and_retracts_invalid_citations(
    monkeypatch,
):
    citation = [None]
    calls = []

    async def completion(**kwargs):
        calls.append(kwargs)
        payload = json.loads(kwargs["messages"][1]["content"])
        source_id = payload["evidence"][0]["id"]
        raw = json.dumps(
            {
                "answer": '合成回答包含中文与"引用"。',
                "citations": [citation[0] or source_id],
            },
            ensure_ascii=True,
        )

        async def stream():
            for char in raw:
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=char))]
                )

        return stream()

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(acompletion=completion))
    with TestClient(create_app(Settings(mode="demo"))) as client:
        health = client.app.state.services.health
        health.mode = "live"
        settings = Settings(mode="live")
        health.gateway = LLMGateway(settings)
        consent = {
            "accepted": True,
            "notice_id": client.get("/api/qa/disclosure").json()["notice_id"],
            "scopes": ["question"],
        }
        result = frames(
            client.post(
                "/api/qa/stream",
                json={"question": "BMI问卷字段是什么意思？", "model_consent": consent},
            )
        )
        assert result[-1][1]["status"] == "available"
        deltas = [data["text"] for event, data in result if event == "delta"]
        assert "".join(deltas) == result[-1][1]["answer"]
        assert (
            calls[0]["stream"] is True
            and result[-1][1]["context_budget"]["used"] <= settings.context_max_bytes
        )
        citation[0] = "invented"
        invalid = frames(
            client.post(
                "/api/qa/stream",
                json={"question": "BMI问卷字段是什么意思？", "model_consent": consent},
            )
        )
        assert any(event == "delta" for event, _ in invalid)
        assert any(event == "reset" for event, _ in invalid)
        assert (
            invalid[-1][1]["status"] == "unavailable"
            and invalid[-1][1]["evidence"] == []
        )


def test_personal_stream_preserves_csrf_ownership_and_commits_one_turn():
    write = {"X-Requested-With": "diabetes-ui"}
    with TestClient(create_app(Settings(mode="demo"))) as client:
        for name in ["alice", "bob"]:
            client.post(
                "/api/auth/register",
                json={"username": name, "password": "stream-test-password"},
                headers=write,
            )
        token = client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "stream-test-password"},
            headers=write,
        ).json()["csrf"]
        headers = {**write, "X-CSRF-Token": token}
        conversation = client.post(
            "/api/me/conversations", json={}, headers=headers
        ).json()["id"]
        path = f"/api/me/conversations/{conversation}/messages/stream"
        assert client.post(path, json={"question": "BMI是什么？"}).status_code == 403
        answer = frames(
            client.post(path, json={"question": "BMI是什么？"}, headers=headers)
        )[-1][1]
        assert answer["status"] == "demo_excerpt" and answer["trace_id"]
        assert len(client.get(path.removesuffix("/stream")).json()["items"]) == 2
        token = client.post(
            "/api/auth/login",
            json={"username": "bob", "password": "stream-test-password"},
            headers=write,
        ).json()["csrf"]
        assert (
            client.post(
                path,
                json={"question": "BMI是什么？"},
                headers={**write, "X-CSRF-Token": token},
            ).status_code
            == 404
        )
