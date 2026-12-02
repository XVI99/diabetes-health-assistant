"""Exercise bounded production gateway cleanup with controlled SDK streams.

No network, cloud model, personal data or service startup. A local cancellation
attempt cannot prove that a remote provider stopped inference.
"""

import argparse
import asyncio
import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import ModelUnavailable
from diabetes_platform.domain.health.model_consent import disclosure, permitted
from diabetes_platform.infrastructure.llm.capacity import shared_budget
from diabetes_platform.infrastructure.llm.gateway import (
    STREAM_CLOSE_CANCEL_GRACE_SECONDS,
    STREAM_CLOSE_TIMEOUT_SECONDS,
    LLMGateway,
)
from diabetes_platform.schemas.model_consent import ModelConsent

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    "normal_hanging_close",
    "canceled_hanging_close",
    "provider_failure_hanging_close",
    "provider_failure_raising_close",
    "timeout_hanging_close",
    "normal_raising_close",
    "canceled_during_close",
    "normal_noncooperative_close",
)


async def cleanup_case(case):
    if case not in CASES:
        raise ValueError("Unknown cleanup experiment")
    settings = Settings(mode="demo", env_file=False)
    settings.mode = "live"
    settings.model = "openai/controlled-sdk-stream"
    settings.base_url = "http://127.0.0.1:1/v1"
    settings.llm_max_concurrency = 1
    settings.llm_max_waiting = 1
    settings.llm_queue_timeout = 0.05
    settings.llm_total_timeout = 0.03
    budget = shared_budget(settings)
    iter_entered, close_entered = asyncio.Event(), asyncio.Event()
    close_finished, close_canceled, release_close = (
        asyncio.Event(), asyncio.Event(), asyncio.Event()
    )
    original_error = RuntimeError("controlled provider failure")
    closing_with_slot = False

    class ControlledStream:
        sent = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            iter_entered.set()
            if case in {"canceled_hanging_close", "timeout_hanging_close"}:
                await asyncio.Event().wait()
            if case.startswith("provider_failure"):
                raise original_error
            if self.sent:
                raise StopAsyncIteration
            self.sent = True
            return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                content=json.dumps({"answer": "Synthetic answer", "citations": ["e1"]})
            ))])

        async def aclose(self):
            nonlocal closing_with_slot
            closing_with_slot = budget.active == 1
            close_entered.set()
            try:
                if case.endswith("raising_close"):
                    raise RuntimeError("controlled close failure")
                try:
                    await release_close.wait()
                except asyncio.CancelledError:
                    close_canceled.set()
                    if case == "normal_noncooperative_close":
                        await release_close.wait()
                    else:
                        raise
            finally:
                close_finished.set()

    async def completion(**kwargs):
        return ControlledStream()

    async def callback(*args):
        pass

    notice = disclosure(settings)
    consent = ModelConsent(accepted=True, notice_id=notice["notice_id"], scopes=["question"])
    started = time.perf_counter()
    with patch.dict(sys.modules, {"litellm": SimpleNamespace(acompletion=completion)}):
        with permitted(notice, consent):
            request = asyncio.create_task(LLMGateway(settings).generate(
                "answer", "Synthetic question", {}, [{"id": "e1", "text": "Evidence"}],
                callback=callback,
            ))
        try:
            if case == "canceled_hanging_close":
                await asyncio.wait_for(iter_entered.wait(), 1)
                request.cancel()
            await asyncio.wait_for(close_entered.wait(), 1)
            if case == "canceled_during_close":
                request.cancel()
            done, _ = await asyncio.wait({request}, timeout=1)
            elapsed_ms = (time.perf_counter() - started) * 1000
            outcome, cause, original_preserved = "unfinished", None, False
            if done:
                try:
                    response = request.result()
                    outcome = "completed"
                    original_preserved = response["citations"] == ["e1"]
                except asyncio.CancelledError:
                    outcome, original_preserved = "canceled", True
                except ModelUnavailable as error:
                    outcome = "model_unavailable"
                    cause = type(error.__cause__).__name__
                    original_preserved = (
                        error.__cause__ is original_error
                        if case.startswith("provider_failure")
                        else isinstance(error.__cause__, TimeoutError)
                    )
            local_close_finished_at_release = close_finished.is_set()
            no_leak = budget.active == budget.waiting == 0
            reusable = False
            if no_leak:
                async with budget.slot():
                    reusable = budget.active == 1
            expected = (
                "canceled" if case in {"canceled_hanging_close", "canceled_during_close"}
                else "model_unavailable" if case.startswith(("provider_failure", "timeout"))
                else "completed"
            )
            checks = {
                "bounded_request_completion": bool(done) and elapsed_ms < 1000,
                "expected_outcome": outcome == expected,
                "original_outcome_preserved": original_preserved,
                "capacity_held_during_close": closing_with_slot,
                "capacity_released_after_cleanup_boundary": no_leak,
                "capacity_reusable": reusable,
                "cooperative_close_settled_or_noncooperation_reported": (
                    not local_close_finished_at_release
                    if case == "normal_noncooperative_close"
                    else local_close_finished_at_release
                ),
            }
            return {
                "case": case, "outcome": outcome, "cause_type": cause,
                "elapsed_ms": round(elapsed_ms, 3),
                "close_cancellation_requested": close_canceled.is_set(),
                "local_close_finished_at_capacity_release": local_close_finished_at_release,
                "checks": checks, "budget": budget.snapshot(),
            }
        finally:
            # Release the deliberately noncooperative fake so this harness leaves
            # no background task. Production cannot force a remote peer to stop.
            release_close.set()
            if not request.done():
                request.cancel()
            await asyncio.gather(request, return_exceptions=True)
            await asyncio.wait_for(close_finished.wait(), 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    paths = [
        Path(__file__),
        ROOT / "diabetes_platform/infrastructure/llm/gateway.py",
        ROOT / "diabetes_platform/infrastructure/llm/capacity.py",
    ]
    versions = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    results = [asyncio.run(cleanup_case(case)) for case in CASES]
    passed = all(all(row["checks"].values()) for row in results)
    report = {
        "status": "passed" if passed else "failed",
        "created_at": datetime.now(UTC).isoformat(),
        "scope": "production_gateway_and_capacity_controlled_sdk_stream_no_network",
        "close_timeout_seconds": STREAM_CLOSE_TIMEOUT_SECONDS,
        "close_cancel_grace_seconds": STREAM_CLOSE_CANCEL_GRACE_SECONDS,
        "versions": versions, "results": results,
        "limits": [
            "Local cleanup boundaries do not prove remote model inference stopped",
            "A noncooperative close can remain pending after the bounded cancellation attempt",
            "Controlled SDK streams do not measure provider reliability, cloud latency or clinical quality",
        ],
    }
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": report["status"], "cases": len(results), "checks": sum(len(row["checks"]) for row in results)}))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
