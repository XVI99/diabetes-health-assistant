import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import AppError, ModelOverloaded
from diabetes_platform.domain.health.model_consent import disclosure, permitted
from diabetes_platform.infrastructure.llm.capacity import ModelCallBudget, shared_budget
from diabetes_platform.infrastructure.llm.gateway import LLMGateway
from diabetes_platform.schemas.model_consent import ModelConsent


def test_full_queue_rejects_and_canceled_waiter_releases_waiting_count():
    async def scenario():
        budget = ModelCallBudget(1, 1, 1)
        async with budget.slot():

            async def waiting():
                async with budget.slot():
                    raise AssertionError("waiter should be canceled")

            pending = asyncio.create_task(waiting())
            await asyncio.sleep(0)
            with pytest.raises(ModelOverloaded) as error:
                async with budget.slot():
                    pass
            assert error.value.status == 429
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert budget.waiting == 0
        async with budget.slot():
            assert budget.active == 1
        state = budget.snapshot()
        assert state["active"] == state["waiting"] == 0
        assert state["rejected"] == state["canceled_waits"] == 1

    asyncio.run(scenario())


def test_wait_timeout_and_active_failure_do_not_leak_slots():
    async def scenario():
        budget = ModelCallBudget(1, 1, 0.01)
        async with budget.slot():
            with pytest.raises(ModelOverloaded):
                async with budget.slot():
                    pass
        with pytest.raises(RuntimeError):
            async with budget.slot():
                raise RuntimeError("controlled failure")
        async with budget.slot():
            pass
        assert budget.snapshot()["timed_out"] == 1
        assert budget.active == budget.waiting == 0

    asyncio.run(scenario())


def test_canceling_active_request_releases_slot_and_admits_next_waiter():
    async def scenario():
        budget = ModelCallBudget(1, 1, 1)
        entered = asyncio.Event()

        async def holding():
            async with budget.slot():
                entered.set()
                await asyncio.Event().wait()

        active = asyncio.create_task(holding())
        await entered.wait()

        async def next_request():
            async with budget.slot():
                return "admitted"

        waiting = asyncio.create_task(next_request())
        await asyncio.sleep(0)
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active
        assert await asyncio.wait_for(waiting, 1) == "admitted"
        assert budget.active == budget.waiting == 0

    asyncio.run(scenario())


def test_gateways_share_one_budget_and_conflicting_policy_cannot_split_it():
    async def scenario():
        settings = SimpleNamespace()
        assert shared_budget(settings) is shared_budget(SimpleNamespace())
        with pytest.raises(ValueError, match="一套"):
            shared_budget(SimpleNamespace(llm_max_concurrency=7))

    asyncio.run(scenario())


def test_gateway_rechecks_consent_after_queue_and_never_sends_stale_context(
    monkeypatch,
):
    calls = []

    async def fake_completion(**kwargs):
        calls.append(kwargs)
        content = json.dumps({"rewritten_question": "独立测试问题"})
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    monkeypatch.setitem(
        sys.modules, "litellm", SimpleNamespace(acompletion=fake_completion)
    )
    settings = Settings(mode="demo")
    settings.mode = "live"
    settings.llm_max_concurrency = 1
    gateway = LLMGateway(settings)
    notice = disclosure(settings)
    consent = ModelConsent(
        accepted=True, notice_id=notice["notice_id"], scopes=["question"]
    )

    async def scenario():
        gate = shared_budget(settings)
        async with gate.slot():
            with permitted(notice, consent):
                pending = asyncio.create_task(
                    gateway.generate("qa_rewrite", "测试问题", {}, [])
                )
            for _ in range(100):
                if gate.waiting:
                    break
                await asyncio.sleep(0)
            assert gate.waiting == 1
            settings.model = "changed-after-queue"
        with pytest.raises(AppError):
            await pending
        assert calls == []
        assert gate.active == gate.waiting == 0

    asyncio.run(scenario())


def test_invalid_capacity_configuration_is_rejected(monkeypatch):
    for name, value in (
        ("LLM_MAX_CONCURRENCY", "0"),
        ("LLM_MAX_WAITING", "-1"),
        ("LLM_QUEUE_TIMEOUT_SECONDS", "0"),
    ):
        with monkeypatch.context() as scoped:
            scoped.setenv(name, value)
            with pytest.raises(ValueError):
                Settings(mode="demo")
