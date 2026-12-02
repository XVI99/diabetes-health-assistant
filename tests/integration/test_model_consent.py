"""No actual model calls: verify authorization before any retrieval or generation."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.health.model_consent import disclosure, permitted
from diabetes_platform.infrastructure.llm.gateway import LLMGateway
from diabetes_platform.schemas.model_consent import ModelConsent


def approved(client, scopes=None):
    return {
        "accepted": True,
        "notice_id": client.get("/api/qa/disclosure").json()["notice_id"],
        "scopes": scopes or ["question", "assessment", "history"],
    }


def questionnaire():
    return json.loads((ROOT / "examples/assessment.json").read_text(encoding="utf-8"))


def login(client):
    headers = {"X-Requested-With": "diabetes-ui"}
    body = {"username": "consent_test", "password": "synthetic-test-password"}
    client.post("/api/auth/register", json=body, headers=headers)
    token = client.post("/api/auth/login", json=body, headers=headers).json()["csrf"]
    return {**headers, "X-CSRF-Token": token}


@pytest.mark.parametrize("path", ["/api/qa", "/api/qa/stream"])
@pytest.mark.parametrize(
    "case,status", [("missing", 403), ("refused", 403), ("stale", 409), ("scope", 403)]
)
def test_qa_denied_before_retrieval_and_generation(monkeypatch, path, case, status):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        health = client.app.state.services.health
        health.mode = "live"
        search = AsyncMock(side_effect=AssertionError("must not retrieve"))
        generate = AsyncMock(side_effect=AssertionError("must not generate"))
        monkeypatch.setattr(health.knowledge, "search", search)
        monkeypatch.setattr(health.gateway, "generate", generate)
        body = {"question": "结合问卷解释BMI", "features": questionnaire()["features"]}
        if case != "missing":
            body["model_consent"] = approved(client)
            if case == "refused":
                body["model_consent"]["accepted"] = False
            if case == "stale":
                body["model_consent"]["notice_id"] = "0" * 64
            if case == "scope":
                body["model_consent"]["scopes"] = ["question"]
        response = client.post(path, json=body)
        assert response.status_code == status, response.text
        assert "text/event-stream" not in response.headers.get("content-type", "")
        search.assert_not_called()
        generate.assert_not_called()


def test_storage_consent_does_not_allow_model_and_prediction_still_works(monkeypatch):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        health = client.app.state.services.health
        health.mode = "live"
        retrieve = AsyncMock(side_effect=AssertionError("must not retrieve"))
        generate = AsyncMock(side_effect=AssertionError("must not generate"))
        monkeypatch.setattr(health.knowledge, "retrieve", retrieve)
        monkeypatch.setattr(health.gateway, "generate", generate)
        body = {**questionnaire(), "consent_to_store": True}
        result = client.post("/api/me/assessments", json=body, headers=headers)
        assert result.status_code == 201
        assert result.json()["prediction"]["model_version"]
        assert "未授权" in result.json()["advice"]["message"]
        assert len(client.get("/api/me/assessments").json()["items"]) == 1
        retrieve.assert_not_called()
        generate.assert_not_called()


@pytest.mark.parametrize("suffix", ["", "/stream"])
def test_personal_history_requires_its_own_scope_and_per_call_consent(
    monkeypatch, suffix
):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        cid = client.post("/api/me/conversations", json={}, headers=headers).json()[
            "id"
        ]
        path = f"/api/me/conversations/{cid}/messages"
        assert (
            client.post(
                path, json={"question": "BMI是什么？"}, headers=headers
            ).status_code
            == 200
        )
        health = client.app.state.services.health
        health.mode = "live"
        generate = AsyncMock(
            return_value={
                "answer": "受控回答",
                "citations": ["diabetes-model-not-diagnosis"],
            }
        )
        monkeypatch.setattr(health.gateway, "generate", generate)
        response = client.post(
            path + suffix,
            json={
                "question": "BMI是什么？",
                "model_consent": approved(client, ["question"]),
            },
            headers=headers,
        )
        assert response.status_code == 403
        generate.assert_not_called()
        response = client.post(
            path + suffix,
            json={"question": "BMI是什么？", "model_consent": approved(client)},
            headers=headers,
        )
        assert response.status_code == 200
        assert generate.await_count == 1
        assert len(generate.call_args.args[2]["history"]) == 2
        assert (
            client.post(
                path + suffix, json={"question": "BMI是什么？"}, headers=headers
            ).status_code
            == 403
        )
        assert generate.await_count == 1


def test_recipient_change_invalidates_notice_and_hides_url_credentials():
    settings = Settings(mode="live")
    settings.base_url = "https://user:secret@example.test/v1?api_key=secret"
    notice = disclosure(settings)
    assert "secret" not in json.dumps(notice)
    consent = ModelConsent(
        accepted=True, notice_id=notice["notice_id"], scopes=["question"]
    )
    settings.model = "different-model"
    from diabetes_platform.domain.health.model_consent import validate_consent

    with pytest.raises(AppError, match="配置"):
        validate_consent(disclosure(settings), consent)


def test_generation_guard_is_task_local_and_resets_even_on_exception():
    settings = Settings(mode="live")
    gateway = LLMGateway(settings)
    notice = disclosure(settings)
    consent = ModelConsent(
        accepted=True, notice_id=notice["notice_id"], scopes=["question"]
    )

    async def scenario():
        ready = asyncio.Event()

        async def authorized():
            with permitted(notice, consent):
                ready.set()
                await asyncio.sleep(0.01)
                raise RuntimeError("test cancellation/exception cleanup")

        async def denied():
            await ready.wait()
            with pytest.raises(AppError, match="外发授权"):
                await gateway.generate("answer", "BMI是什么？", {}, [{"id": "x"}])

        outcomes = await asyncio.gather(authorized(), denied(), return_exceptions=True)
        assert isinstance(outcomes[0], RuntimeError)
        assert outcomes[1] is None
        with pytest.raises(AppError, match="外发授权"):
            await gateway.generate(
                "qa_rewrite", "它是什么？", {"history": [{"text": "BMI"}]}, []
            )

    asyncio.run(scenario())


def test_remote_embedding_is_gated_even_in_demo(monkeypatch):
    settings = Settings(mode="demo")
    with TestClient(create_app(settings)) as client:
        # Configure only after public seed indexing: this test must not call any real embedder.
        settings.embedding_model = "synthetic-embedding"
        settings.embedding_base_url = "https://embedding.example.test/v1"
        search = AsyncMock(side_effect=AssertionError("no retrieval without consent"))
        monkeypatch.setattr(
            client.app.state.services.health.knowledge, "search", search
        )
        response = client.post("/api/qa", json={"question": "BMI是什么？"})
        assert response.status_code == 403
        search.assert_not_called()
        assert client.get("/api/qa/disclosure").json()["required"] is True


def test_authorized_advice_carries_only_explicit_scope_and_consumes_no_storage_permission(
    monkeypatch,
):
    import sys
    from types import SimpleNamespace

    calls = []

    async def complete(**kwargs):
        payload = json.loads(kwargs["messages"][1]["content"])
        calls.append(payload)
        assert payload["context"]["prediction"]["model_version"]
        assert len(payload["context"]["questionnaire"]) == 16
        content = {
            "summary": "合成建议",
            "recommendations": ["合成建议"],
            "follow_up": ["合成复查提示"],
            "citations": [payload["evidence"][0]["id"]],
        }
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=json.dumps(content)))
            ]
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(acompletion=complete))
    with TestClient(create_app(Settings(mode="demo"))) as client:
        health = client.app.state.services.health
        health.mode = "live"
        health.gateway = LLMGateway(Settings(mode="live"))
        body = {
            **questionnaire(),
            "model_consent": approved(client, ["question", "assessment"]),
        }
        result = client.post("/api/assessment", json=body)
        assert result.status_code == 200
        assert result.json()["advice"]["status"] == "available", result.text
        assert len(calls) == 1
        assert "model_consent" not in json.dumps(calls)
        assert (
            client.post("/api/assessment", json=questionnaire()).json()["advice"][
                "status"
            ]
            == "unavailable"
        )
        assert len(calls) == 1


def test_direct_workflow_cannot_bypass_consent():
    from diabetes_platform.domain.health.query import HealthQueryWorkflow

    with TestClient(create_app(Settings(mode="demo"))) as client:
        health = client.app.state.services.health
        health.mode = "live"
        with pytest.raises(AppError, match="外发授权"):
            asyncio.run(HealthQueryWorkflow(health).answer("BMI是什么？"))


@pytest.mark.parametrize("invalid", ["true", 1])
def test_consent_requires_strict_boolean(invalid):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        client.app.state.services.health.mode = "live"
        consent = approved(client)
        consent["accepted"] = invalid
        assert (
            client.post(
                "/api/qa", json={"question": "BMI是什么？", "model_consent": consent}
            ).status_code
            == 422
        )
