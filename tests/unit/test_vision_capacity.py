"""Shared generation admission across chat and vision, with a no-network SDK."""

import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import ModelOverloaded, ModelUnavailable
from diabetes_platform.domain.health.model_consent import disclosure, permitted
from diabetes_platform.infrastructure.llm.capacity import shared_budget
from diabetes_platform.infrastructure.llm.gateway import LLMGateway
from diabetes_platform.infrastructure.llm.ingestion import VisionCaptioner
from diabetes_platform.schemas.model_consent import ModelConsent


def settings_for_capacity(concurrency=2, max_waiting=16):
    settings = Settings(mode="demo", env_file=False)
    settings.mode = "live"
    settings.model = "openai/controlled-chat"
    settings.base_url = "http://127.0.0.1:1/v1"
    settings.vision_model = "openai/controlled-vision"
    settings.vision_base_url = "http://127.0.0.1:1/v1"
    settings.vision_api_key = "synthetic-test-key"
    settings.llm_max_concurrency = concurrency
    settings.llm_max_waiting = max_waiting
    settings.llm_queue_timeout = 1
    return settings


async def mixed_generation_burst(concurrency):
    settings = settings_for_capacity(concurrency)
    budget = shared_budget(settings)
    active = peak = vision_active = vision_peak = closed = 0
    calls = []

    async def completion(**kwargs):
        nonlocal active, peak, vision_active, vision_peak, closed
        visual = kwargs["model"] == settings.vision_model
        active += 1
        peak = max(peak, active)
        vision_active += int(visual)
        vision_peak = max(vision_peak, vision_active)
        calls.append("vision" if visual else "chat")
        try:
            await asyncio.sleep(0.01)
            text = "Synthetic caption" if visual else json.dumps({"rewritten_question": "Synthetic question"})
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
        finally:
            active -= 1
            vision_active -= int(visual)
            closed += 1

    # Distinct adapters and gateways must share one generation budget. Each
    # captioner's own two-call limit remains independently more restrictive.
    captioner = VisionCaptioner(settings)
    gateways = [LLMGateway(settings), LLMGateway(settings)]
    notice = disclosure(settings)
    consent = ModelConsent(accepted=True, notice_id=notice["notice_id"], scopes=["question"])
    with (
        patch.dict(sys.modules, {"litellm": SimpleNamespace(acompletion=completion)}),
        permitted(notice, consent),
    ):
        await asyncio.gather(
            *(captioner.describe(b"Synthetic image", "image/png", "Synthetic context") for _ in range(6)),
            *(gateways[index % 2].generate("qa_rewrite", "Synthetic question", {}, []) for index in range(4)),
        )
    return {
        "checks": {
            "provider_peak_within_shared_limit": peak <= concurrency,
            "vision_peak_within_local_limit": vision_peak <= min(2, concurrency),
            "both_adapter_kinds_exercised": set(calls) == {"chat", "vision"},
            "all_expected_calls_completed": len(calls) == closed == 10,
            "no_capacity_leak": budget.active == budget.waiting == active == vision_active == 0,
            "accepted_requests_within_shared_limit": budget.peak_active <= concurrency,
        },
        "provider_peak": peak,
        "vision_provider_peak": vision_peak,
        "provider_calls": len(calls),
        "budget": budget.snapshot(),
    }


@pytest.mark.parametrize("concurrency", [1, 2, 4])
def test_chat_and_vision_share_budget_while_vision_keeps_lower_local_limit(concurrency):
    report = asyncio.run(mixed_generation_burst(concurrency))
    assert all(report["checks"].values()), report


def test_vision_overload_is_preserved_without_calling_provider():
    async def scenario():
        settings = settings_for_capacity(1, 0)
        calls = []

        async def completion(**kwargs):
            calls.append(kwargs)
            raise AssertionError("Full shared budget must reject before transmission")

        with patch.dict(sys.modules, {"litellm": SimpleNamespace(acompletion=completion)}):
            async with shared_budget(settings).slot():
                with pytest.raises(ModelOverloaded) as error:
                    await VisionCaptioner(settings).describe(b"Synthetic image", "image/png", "")
                assert error.value.status == 429
        assert calls == []
        assert shared_budget(settings).active == shared_budget(settings).waiting == 0

    asyncio.run(scenario())


def test_canceling_active_vision_releases_capacity_and_closes_provider_coroutine():
    async def scenario():
        settings = settings_for_capacity(1)
        entered, closed = asyncio.Event(), asyncio.Event()

        async def completion(**kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        with patch.dict(sys.modules, {"litellm": SimpleNamespace(acompletion=completion)}):
            pending = asyncio.create_task(VisionCaptioner(settings).describe(b"Synthetic image", "image/png", ""))
            await asyncio.wait_for(entered.wait(), 1)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        budget = shared_budget(settings)
        assert closed.is_set() and budget.active == budget.waiting == 0
        async with budget.slot():
            assert budget.active == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("changed", ["vision_model", "vision_base_url", "vision_api_key", "mode"])
def test_queued_vision_fails_closed_if_recipient_configuration_changes(changed):
    async def scenario():
        settings = settings_for_capacity(1)
        budget = shared_budget(settings)
        calls = []

        async def completion(**kwargs):
            calls.append(kwargs)
            raise AssertionError("Changed visual recipient must not receive queued data")

        with patch.dict(sys.modules, {"litellm": SimpleNamespace(acompletion=completion)}):
            async with budget.slot():
                pending = asyncio.create_task(VisionCaptioner(settings).describe(b"Synthetic image", "image/png", ""))
                for _ in range(100):
                    if budget.waiting:
                        break
                    await asyncio.sleep(0)
                assert budget.waiting == 1
                setattr(settings, changed, "changed-after-queuing")
            with pytest.raises(ModelUnavailable):
                await pending
        assert calls == [] and budget.active == budget.waiting == 0

    asyncio.run(scenario())
