import asyncio

import pytest
from pydantic import BaseModel, ConfigDict

from diabetes_platform.agents.tool_runtime import ToolRegistry, ToolRuntime, ToolSpec
from diabetes_platform.core.errors import AppError


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: int


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: int


def runtime(handler, **policy):
    registry = ToolRegistry()
    registry.register(ToolSpec("read", Input, Output, handler, **policy))
    return ToolRuntime(registry, max_calls=3)


def test_unknown_missing_or_owner_arguments_do_not_execute():
    calls = []

    async def read(args):
        calls.append(args.value)
        return {"value": args.value}

    async def check():
        runner = runtime(read)
        assert (await runner.invoke("shell", {"value": 1})).code == "unknown_tool"
        assert (await runner.invoke("read", {})).code == "invalid_arguments"
        assert (
            await runner.invoke("read", {"value": 1, "user_id": "foreign"})
        ).code == "invalid_arguments"
        assert (await runner.invoke("read", {"value": "1"})).code == "invalid_arguments"
        assert runner.calls == 0 and calls == []

    asyncio.run(check())


def test_duplicate_call_reuses_validated_result_and_rejects_id_conflict():
    calls = []

    async def read(args):
        calls.append(args.value)
        return {"value": args.value}

    async def check():
        runner = runtime(read)
        first = await runner.invoke("read", {"value": 1}, call_id="first")
        first.data["value"] = 99
        second = await runner.invoke("read", {"value": 1}, call_id="second")
        assert second.reused and second.data == {"value": 1} and calls == [1]
        assert (
            await runner.invoke("read", {"value": 2}, call_id="first")
        ).code == "call_id_conflict"

    asyncio.run(check())


def test_only_explicitly_safe_transient_errors_retry_and_budget_counts_attempts():
    calls = []

    async def read(args):
        calls.append(args.value)
        if len(calls) == 1:
            raise AppError("private provider message", 503)
        return {"value": args.value}

    async def check():
        runner = runtime(read, retry_safe=True, max_attempts=2)
        result = await runner.invoke("read", {"value": 1})
        assert result.ok and result.attempts == 2 and runner.calls == 2
        await runner.invoke("read", {"value": 2})
        assert (await runner.invoke("read", {"value": 3})).code == "budget_exhausted"
        assert "private" not in str(runner.journal)

    asyncio.run(check())


@pytest.mark.parametrize(
    "status,code",
    [(403, "permission_denied"), (409, "stale_state"), (422, "invalid_arguments")],
)
def test_permission_conflict_and_bad_arguments_are_not_retried(status, code):
    calls = []

    async def read(args):
        calls.append(args.value)
        raise AppError("not exported", status)

    async def check():
        result = await runtime(read, retry_safe=True, max_attempts=2).invoke(
            "read", {"value": 1}
        )
        assert result.code == code and result.attempts == len(calls) == 1

    asyncio.run(check())


def test_output_validation_and_caller_cancellation_are_not_success():
    async def invalid(args):
        return {"value": "wrong-type"}

    async def canceled(args):
        raise asyncio.CancelledError

    async def check():
        assert (
            await runtime(invalid).invoke("read", {"value": 1})
        ).code == "invalid_output"
        with pytest.raises(asyncio.CancelledError):
            await runtime(canceled).invoke("read", {"value": 1})

    asyncio.run(check())


def test_timeout_is_bounded_even_when_tool_suppresses_cancellation():
    release = None

    async def late(args):
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await release.wait()
        return {"value": args.value}

    async def check():
        nonlocal release
        release = asyncio.Event()
        runner = runtime(late, timeout_seconds=0.01)
        before = asyncio.get_running_loop().time()
        result = await runner.invoke("read", {"value": 1})
        assert result.code == "timeout" and not result.ok
        assert asyncio.get_running_loop().time() - before < 0.5
        release.set()
        await asyncio.sleep(0.01)
        assert not runner.draining and runner.cache == {}

    asyncio.run(check())


def test_registry_does_not_allow_unsafe_retry_policy():
    async def read(args):
        return {"value": 1}

    with pytest.raises(ValueError):
        ToolSpec("paid", Input, Output, read, max_attempts=2)


def test_concurrent_duplicates_execute_once_and_gate_rejection_is_structured():
    calls = []

    async def read(args):
        calls.append(args.value)
        await asyncio.sleep(0.01)
        return {"value": args.value}

    async def denied():
        raise AppError("not exported", 409)

    async def check():
        runner = runtime(read)
        a, b = await asyncio.gather(
            runner.invoke("read", {"value": 1}), runner.invoke("read", {"value": 1})
        )
        assert a.ok and b.reused and calls == [1]
        runner.gate = denied
        result = await runner.invoke("read", {"value": 1})
        assert not result.ok and result.code == "stale_state"

    asyncio.run(check())


def test_slow_permission_gate_is_included_in_total_deadline():
    async def read(args):
        raise AssertionError("permission did not finish")

    async def slow_gate():
        await asyncio.sleep(10)

    async def check():
        runner = runtime(read)
        runner.deadline = asyncio.get_running_loop().time() + 0.01
        runner.gate = slow_gate
        started = asyncio.get_running_loop().time()
        result = await runner.invoke("read", {"value": 1})
        assert result.code == "budget_exhausted" and not runner.calls
        assert asyncio.get_running_loop().time() - started < 0.5

    asyncio.run(check())
