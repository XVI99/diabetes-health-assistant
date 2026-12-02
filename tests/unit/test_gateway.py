# 第1阶段实现；对应讲解见 doc/01 阶段教程。
import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import ModelUnavailable
from diabetes_platform.domain.health.model_consent import disclosure, permitted
from diabetes_platform.infrastructure.llm.gateway import LLMGateway
from diabetes_platform.schemas.model_consent import ModelConsent


@pytest.mark.parametrize(
    "citations,passes", [(["real-id"], True), (["invented-id"], False), ([], False)]
)
def test_gateway_rejects_missing_or_invented_citations(monkeypatch, citations, passes):
    async def fake_completion(**kwargs):
        content = json.dumps(
            {"answer": "受控测试回答", "citations": citations}, ensure_ascii=False
        )
        message = SimpleNamespace(content=content)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    # Replace the SDK module so the test cannot make a cloud request.
    monkeypatch.setitem(
        sys.modules, "litellm", SimpleNamespace(acompletion=fake_completion)
    )
    settings = Settings(mode="demo")
    settings.mode = "live"
    settings.api_key = "test-only-placeholder"
    gateway = LLMGateway(settings)
    notice = disclosure(settings)
    consent = ModelConsent(
        accepted=True, notice_id=notice["notice_id"], scopes=["question"]
    )

    async def run():
        with permitted(notice, consent):
            operation = gateway.generate(
                "answer", "测试", {}, [{"id": "real-id", "text": "受控测试资料"}]
            )
            if passes:
                assert (await operation)["citations"] == ["real-id"]
            else:
                with pytest.raises(ModelUnavailable):
                    await operation

    asyncio.run(run())
