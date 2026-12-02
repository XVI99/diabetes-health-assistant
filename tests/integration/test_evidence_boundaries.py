"""Real workflow/gateway with controlled provider faults; no medical efficacy claims."""

import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from diabetes_platform.core.config import Settings
from diabetes_platform.domain.health.service import HealthService
from diabetes_platform.infrastructure.llm.gateway import LLMGateway
from diabetes_platform.schemas.model_consent import ModelConsent


def build(monkeypatch, *, output=None, current=True, sources=True):
    calls = []
    source = {
        "id": "published-a",
        "title": "合成工程资料",
        "url": "https://example.test/a",
        "text": "本页仅用于验证引用机制，不构成医学资料。",
    }
    knowledge = SimpleNamespace(
        search=AsyncMock(
            return_value={
                "sources": [source] if sources else [],
                "retrieval": {"warnings": [], "routes": []},
            }
        ),
        current=AsyncMock(return_value=[source] if current else []),
    )

    async def completion(**kwargs):
        calls.append(kwargs)
        raw = json.dumps(
            output or {"answer": "合成工程回答", "citations": [source["id"]]}
        )
        if kwargs.get("stream"):

            async def stream():
                for char in raw:
                    yield SimpleNamespace(
                        choices=[SimpleNamespace(delta=SimpleNamespace(content=char))]
                    )

            return stream()
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=raw))]
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(acompletion=completion))
    settings = Settings(mode="demo")
    settings.mode = "live"
    settings.api_key = "isolated-unused-key"
    service = HealthService(
        None, knowledge, LLMGateway(settings), "live", settings=settings
    )
    consent = ModelConsent(
        accepted=True,
        notice_id=service.model_disclosure()["notice_id"],
        scopes=["question"],
    )
    return service, consent, calls


@pytest.mark.parametrize(
    "citations", [["invented"], ["published-a", "published-a"], []]
)
def test_invalid_citations_retract_streamed_draft(monkeypatch, citations):
    health, consent, calls = build(
        monkeypatch, output={"answer": "模型可能先输出这段草稿", "citations": citations}
    )
    events = []

    async def emit(event, data):
        events.append((event, data))

    result = asyncio.run(
        health.answer("BMI是什么？", model_consent=consent, callback=emit)
    )
    assert len(calls) == 1 and any(kind == "delta" for kind, _ in events)
    assert any(kind == "reset" for kind, _ in events)
    assert result["status"] == "unavailable" and not result["evidence"]
    assert "草稿" not in result["answer"]


def test_source_withdrawn_during_generation_is_not_a_final_reference(monkeypatch):
    health, consent, calls = build(monkeypatch, current=False)
    events = []

    async def emit(event, data):
        events.append((event, data))

    result = asyncio.run(
        health.answer("BMI是什么？", model_consent=consent, callback=emit)
    )
    assert len(calls) == 1 and health.knowledge.current.await_count == 1
    assert result["status"] == "unavailable" and result["evidence"] == []
    assert any(kind == "reset" for kind, _ in events)


def test_no_evidence_never_calls_generator_and_retry_stops_after_one(monkeypatch):
    health, consent, calls = build(monkeypatch, sources=False)
    result = asyncio.run(
        health.answer("BMI是什么？", model_consent=consent, allow_retrieval_retry=True)
    )
    assert result["status"] == "insufficient_evidence"
    assert calls == [] and health.knowledge.search.await_count == 2


def test_valid_reference_control_still_produces_an_answer(monkeypatch):
    health, consent, calls = build(monkeypatch)
    result = asyncio.run(health.answer("BMI是什么？", model_consent=consent))
    assert result["status"] == "available" and len(calls) == 1
    assert [item["id"] for item in result["evidence"]] == ["published-a"]
