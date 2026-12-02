"""Exercise the production model gateway under bounded synthetic load, no network.

Only the SDK transport is controlled; admission, consent, timeouts and JSON
validation are production code. These timings are NOT cloud model performance.
"""

import argparse
import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import ModelOverloaded
from diabetes_platform.domain.health.model_consent import disclosure, permitted
from diabetes_platform.infrastructure.llm.capacity import shared_budget
from diabetes_platform.infrastructure.llm.gateway import LLMGateway
from diabetes_platform.schemas.model_consent import ModelConsent


async def burst(settings):
    active = peak = calls = closed = 0

    async def completion(**kwargs):
        nonlocal active, peak, calls, closed
        active += 1
        calls += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.04)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps({"rewritten_question": "合成独立问题"})
                        )
                    )
                ]
            )
        finally:
            active -= 1
            closed += 1

    gateways = [LLMGateway(settings), LLMGateway(settings)]
    notice = disclosure(settings)
    consent = ModelConsent(
        accepted=True, notice_id=notice["notice_id"], scopes=["question"]
    )

    async def request(index):
        started = time.perf_counter()
        try:
            with permitted(notice, consent):
                await gateways[index % 2].generate("qa_rewrite", "合成问题", {}, [])
            status = "completed"
        except ModelOverloaded:
            status = "rejected"
        return {
            "id": index,
            "status": status,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        }

    with patch.dict(sys.modules, {"litellm": SimpleNamespace(acompletion=completion)}):
        rows = await asyncio.gather(*(request(i) for i in range(12)))
    budget = shared_budget(settings).snapshot()
    checks = {
        "shared_across_two_gateways": peak <= 2,
        "waiting_bounded": budget["peak_waiting"] <= 3,
        "provider_called_only_when_admitted": calls
        == sum(row["status"] == "completed" for row in rows),
        "overload_observed": any(row["status"] == "rejected" for row in rows),
        "provider_closed": calls == closed and active == 0,
        "no_capacity_leak": budget["active"] == budget["waiting"] == 0,
    }
    return {
        "requests": rows,
        "budget": budget,
        "provider_calls": calls,
        "provider_peak": peak,
        "checks": checks,
    }


async def cancellation(settings):
    settings.llm_max_concurrency = 1
    settings.llm_max_waiting = 1
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def completion(**kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    notice = disclosure(settings)
    consent = ModelConsent(
        accepted=True, notice_id=notice["notice_id"], scopes=["question"]
    )

    async def request():
        with permitted(notice, consent):
            await LLMGateway(settings).generate("qa_rewrite", "合成问题", {}, [])

    with patch.dict(sys.modules, {"litellm": SimpleNamespace(acompletion=completion)}):
        task = asyncio.create_task(request())
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    budget = shared_budget(settings)
    async with budget.slot():
        reused = budget.active == 1
    return {
        "checks": {
            "provider_finally_ran": closed.is_set(),
            "capacity_reusable": reused,
            "no_capacity_leak": budget.active == budget.waiting == 0,
        },
        "budget": budget.snapshot(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    settings = Settings(mode="demo", env_file=False)
    settings.mode = "live"
    settings.model = "openai/synthetic-controlled-provider"
    settings.base_url = "http://127.0.0.1:1/v1"
    settings.llm_max_concurrency, settings.llm_max_waiting = 2, 3
    settings.llm_queue_timeout = 1
    results = {
        "burst": asyncio.run(burst(settings)),
        "cancel": asyncio.run(cancellation(settings)),
    }
    passed = all(all(row["checks"].values()) for row in results.values())
    report = {
        "status": "passed" if passed else "failed",
        "created_at": datetime.now(UTC).isoformat(),
        "scope": "real_gateway_consent_and_capacity_with_controlled_sdk_no_cloud_no_network",
        "results": results,
        "limits": [
            "Per process/event loop, not a distributed quota",
            "No cloud latency, throughput or real Token cost inferred",
        ],
    }
    (args.output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "status": report["status"],
                "checks": sum(len(row["checks"]) for row in results.values()),
            }
        )
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
