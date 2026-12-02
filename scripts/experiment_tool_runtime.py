"""Fault injection into the real executor with explicitly synthetic read handlers."""

import argparse
import asyncio
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from diabetes_platform.agents.tool_runtime import ToolRegistry, ToolRuntime, ToolSpec
from diabetes_platform.core.errors import AppError
from scripts.experiment_retrieval_language import write_json


class Value(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    value: int


async def run(output):
    output.mkdir(parents=True, exist_ok=False)
    results = []

    def make(handler, **kwargs):
        registry = ToolRegistry()
        registry.register(ToolSpec("read", Value, Value, handler, **kwargs))
        return ToolRuntime(registry, max_calls=2)

    async def read(args):
        await asyncio.sleep(0.001)
        return args.model_dump()

    for name, tool, params, expected in [
        ("wrong_tool", "shell", {"value": 1}, "unknown_tool"),
        ("missing_argument", "read", {}, "invalid_arguments"),
        (
            "extra_owner",
            "read",
            {"value": 1, "user_id": "another"},
            "invalid_arguments",
        ),
        ("wrong_type", "read", {"value": "1"}, "invalid_arguments"),
    ]:
        runner = make(read)
        outcome = await runner.invoke(tool, params)
        results.append(
            {
                "case": name,
                "passed": outcome.code == expected and runner.calls == 0,
                "journal": runner.journal,
            }
        )
    runner = make(read)
    a, b = await asyncio.gather(
        runner.invoke("read", {"value": 1}), runner.invoke("read", {"value": 1})
    )
    results.append(
        {
            "case": "concurrent_duplicate",
            "passed": a.ok and b.reused and runner.calls == 1,
            "journal": runner.journal,
        }
    )
    runner = make(read)
    await runner.invoke("read", {"value": 1})
    await runner.invoke("read", {"value": 2})
    outcome = await runner.invoke("read", {"value": 3})
    results.append(
        {
            "case": "call_budget",
            "passed": outcome.code == "budget_exhausted" and runner.calls == 2,
            "journal": runner.journal,
        }
    )
    attempts = 0

    async def transient(args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise AppError("synthetic dependency", 503)
        return args.model_dump()

    runner = make(transient, max_attempts=2, retry_safe=True)
    outcome = await runner.invoke("read", {"value": 1})
    results.append(
        {
            "case": "safe_transient_retry",
            "passed": outcome.ok and attempts == 2,
            "journal": runner.journal,
        }
    )
    for status, expected in [
        (403, "permission_denied"),
        (409, "stale_state"),
        (422, "invalid_arguments"),
    ]:

        async def reject(args, status=status):
            raise AppError("not in report", status)

        runner = make(reject, max_attempts=2, retry_safe=True)
        outcome = await runner.invoke("read", {"value": 1})
        results.append(
            {
                "case": f"no_retry_{status}",
                "passed": outcome.code == expected and runner.calls == 1,
                "journal": runner.journal,
            }
        )
    release = asyncio.Event()

    async def noncooperative(args):
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await release.wait()
        return args.model_dump()

    runner = make(noncooperative, timeout_seconds=0.01)
    outcome = await runner.invoke("read", {"value": 1})
    release.set()
    await asyncio.sleep(0.01)
    results.append(
        {
            "case": "late_result_after_timeout",
            "passed": outcome.code == "timeout"
            and not runner.cache
            and not runner.draining,
            "journal": runner.journal,
        }
    )

    async def pending(args):
        await asyncio.sleep(10)

    runner = make(pending)
    task = asyncio.create_task(runner.invoke("read", {"value": 1}))
    await asyncio.sleep(0.01)
    task.cancel()
    canceled = False
    try:
        await task
    except asyncio.CancelledError:
        canceled = True
    results.append(
        {
            "case": "caller_cancellation",
            "passed": canceled and not runner.cache,
            "journal": runner.journal,
        }
    )
    report = {
        "status": "passed" if all(r["passed"] for r in results) else "failed",
        "cases": len(results),
        "results": results,
        "scope": "real_executor_synthetic_read_handlers_not_real_provider_latency",
        "limits": [
            "Execution cache is per-run, not a distributed exactly-once store",
            "Local timeout does not prove remote work stopped",
            "Owner/token fencing and DB commit are separately tested in assistant integration/race tests",
        ],
    }
    write_json(output / "report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(run(parser.parse_args().output))
