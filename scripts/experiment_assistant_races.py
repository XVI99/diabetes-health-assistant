"""Exercise real assistant/repository races using isolated synthetic SQLite data.

The controlled gateway deliberately swallows cancellation and returns late. No
network calls, application configuration, private records, or credentials are used.
This proves local execution/commit boundaries, not cloud erasure or a persistent
cloud-consent-revocation registry (the application has per-request consent).
"""

import argparse
import asyncio
import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import event

from diabetes_platform.agents.health_assistant import HealthAssistant
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.health.service import HealthService
from diabetes_platform.domain.personal.memory import MemoryService
from diabetes_platform.infrastructure.database.assistant import AssistantRepository
from diabetes_platform.infrastructure.database.knowledge_tables import answer_traces
from diabetes_platform.infrastructure.database.personal import PersonalStore
from diabetes_platform.infrastructure.observability import NO_OBSERVABILITY
from diabetes_platform.schemas.assistant import (
    AssistantExecution,
    AssistantRequest,
    MemoryWrite,
)


class Recorder:
    def __init__(self):
        self.started = time.perf_counter()
        self.events = []

    def add(self, action, **values):
        self.events.append({
            "sequence": len(self.events),
            "elapsed_ms": round((time.perf_counter() - self.started) * 1000, 3),
            "action": action,
            **values,
        })


class StaticKnowledge:
    def __init__(self):
        self.sources = [{
            "id": "synthetic-public-evidence",
            "title": "Synthetic software fixture",
            "url": "https://example.test/synthetic",
            "text": "This is synthetic test evidence, not medical advice.",
        }]

    async def search(self, question, **kwargs):
        return {"sources": list(self.sources), "retrieval": {"routes": [], "warnings": []}}

    async def current(self, sources):
        return list(sources)


class NonCooperativeGateway:
    def __init__(self, recorder, expected_calls=1):
        self.recorder = recorder
        self.expected_calls = expected_calls
        self.entered = asyncio.Event()
        self.cancel_seen = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.returned = 0

    async def generate(self, task, question, context, sources, *, callback=None):
        self.calls += 1
        self.recorder.add("model_started", call=self.calls)
        if callback:
            await callback("delta", {"text": "synthetic-unvalidated-draft"})
        # The fixture must be inside its deliberately noncooperative wait before
        # a test mutates ownership. A real callback may now await queue capacity
        # or an execution-token check; signaling before it produced a false race.
        if self.calls >= self.expected_calls:
            self.entered.set()
        self.recorder.add("model_entered_wait")
        while not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancel_seen.set()
                self.recorder.add("model_swallowed_cancellation")
        self.returned += 1
        self.recorder.add("model_returned_late", returned=self.returned)
        return {"answer": "synthetic-late-answer", "citations": [sources[0]["id"]]}


class Harness:
    def __init__(self, directory, *, expected_calls=1):
        directory.mkdir(parents=True, exist_ok=False)
        self.recorder = Recorder()
        self.store = PersonalStore(directory / "synthetic.sqlite")
        answer_traces.create(self.store.engine, checkfirst=True)
        self.user = self.store.register("synthetic_race_owner", "unused-not-a-real-password")["id"]
        self.repository = AssistantRepository(self.store)
        self.memory = MemoryService(self.repository)
        self.gateway = NonCooperativeGateway(self.recorder, expected_calls)
        settings = SimpleNamespace(
            mode="live", model="synthetic-controlled-model", base_url="http://127.0.0.1/not-called",
            embedding_model="", embedding_base_url="", embedding_backend="api",
            qdrant_url="", neo4j_uri="", graph_rag_enabled=False,
            web_search_url="", web_search_enabled=False,
        )
        self.health = HealthService(None, StaticKnowledge(), self.gateway, "live", settings=settings)
        self.assistant = HealthAssistant(self.repository, self.memory, None, self.health, NO_OBSERVABILITY)
        self.cid = self.store.new_conversation(self.user, "Synthetic race experiment", None)["id"]
        self.task_ids = []

    async def plan(self, *, memory=False, question="BMI是什么"):
        row = await self.assistant.plan(self.user, AssistantRequest(
            question=question, conversation_id=self.cid, use_preferences=memory,
        ))
        self.task_ids.append(row["id"])
        self.recorder.add("task_planned", task_index=len(self.task_ids) - 1)
        return row

    def body(self, row, *, memory=False):
        return AssistantExecution.model_validate({
            "expected_revision": row["revision"], "confirm_plan": True,
            "model_consent": {
                "accepted": True, "notice_id": self.health.model_disclosure()["notice_id"],
                "scopes": ["question", "history"] + (["memory"] if memory else []),
            },
        })

    async def callback(self, kind, value):
        self.recorder.add("workflow_event", kind=kind, **{
            key: value[key] for key in ("node", "status") if key in value
        })

    def snapshot(self):
        rows = [self.repository.task(self.user, tid) for tid in self.task_ids]
        messages = self.store.conversation_messages(self.user, self.cid)
        return {
            "conversation_revision": self.store.conversation(self.user, self.cid)["revision"],
            "message_count": len(messages),
            "message_roles": [row["role"] for row in messages],
            "message_sequences": [row["sequence"] for row in messages],
            "committed_assistant_task_ids": [
                row["content"].get("_assistant_task_id") for row in messages if row["role"] == "assistant"
            ],
            "late_answer_in_messages": any("synthetic-late-answer" in json.dumps(row["content"]) for row in messages),
            "tasks": [{
                "id": row["id"], "status": row["status"], "revision": row["revision"],
                "checkpoint_keys": sorted(row["checkpoints"]),
                "has_result": row["result"] is not None,
            } for row in rows],
            "model_calls": self.gateway.calls,
            "model_returns": self.gateway.returned,
        }


async def outcome(execution):
    try:
        value = await asyncio.wait_for(asyncio.shield(execution), 5)
        return {"kind": "returned", "status": value["status"]}
    except AppError as error:
        return {"kind": "rejected", "http_status": error.status}
    except asyncio.CancelledError:
        return {"kind": "canceled"}


async def late_reply_case(directory, action):
    harness = Harness(directory)
    execution = None
    timeout_patch = patch("diabetes_platform.agents.health_assistant.TOTAL_SECONDS", 0.4)
    if action == "total_timeout":
        timeout_patch.start()
    try:
        if action == "forget":
            harness.repository.write_memory(harness.user, MemoryWrite.model_validate({
                "kind": "exercise", "content": "Synthetic preference", "consent_to_store": True,
                "expected_revision": 0, "expires_in_days": 90,
            }))
        row = await harness.plan(memory=action == "forget")
        execution = asyncio.create_task(harness.assistant.execute(
            harness.user, row["id"], harness.body(row, memory=action == "forget"),
            callback=harness.callback,
        ))
        await asyncio.wait_for(harness.gateway.entered.wait(), 5)
        harness.recorder.add("boundary_mutation", mutation=action)
        if action == "forget":
            revision = harness.repository.profile(harness.user)["revision"]
            await asyncio.to_thread(harness.repository.forget, harness.user, "exercise", revision)
        elif action == "cancel":
            current = harness.repository.task(harness.user, row["id"])
            await asyncio.to_thread(harness.repository.stop, harness.user, row["id"], current["revision"])
        elif action == "conversation_update":
            await asyncio.to_thread(harness.store.append_turn, harness.user, harness.cid, 0,
                                    "synthetic-other-request", {"status": "available", "answer": "other-answer"})
        elif action == "request_cancel":
            execution.cancel()
        elif action == "total_timeout":
            harness.recorder.add("waiting_for_real_total_timeout", timeout_seconds=0.4)
        else:
            raise ValueError("Unknown mutation")
        await asyncio.wait_for(harness.gateway.cancel_seen.wait(), 5)
        harness.gateway.release.set()
        result = await outcome(execution)
        state = harness.snapshot()
        expected_messages = 2 if action == "conversation_update" else 0
        passed = (
            result["kind"] != "returned"
            and state["message_count"] == expected_messages
            and not state["late_answer_in_messages"]
            and all(task["status"] not in {"completed", "running"} for task in state["tasks"])
            and state["model_returns"] == 1
        )
        return {"case": f"late_reply_after_{action}", "passed": passed, "outcome": result,
                "state": state, "events": harness.recorder.events}
    finally:
        if action == "total_timeout":
            timeout_patch.stop()
        harness.gateway.release.set()
        if execution is not None and not execution.done():
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)
        harness.store.close()


async def competing_tasks_case(directory):
    harness = Harness(directory, expected_calls=2)
    executions = []
    try:
        one = await harness.plan(question="BMI是什么")
        two = await harness.plan(question="BMI是什么意思")
        executions = [asyncio.create_task(harness.assistant.execute(
            harness.user, row["id"], harness.body(row), callback=harness.callback
        )) for row in (one, two)]
        await asyncio.wait_for(harness.gateway.entered.wait(), 5)
        harness.recorder.add("release_two_distinct_tasks_same_conversation")
        harness.gateway.release.set()
        results = await asyncio.gather(*(outcome(task) for task in executions))
        state = harness.snapshot()
        return {
            "case": "distinct_tasks_compete_for_same_conversation_revision",
            "passed": (
                sum(value["kind"] == "returned" and value["status"] == "completed" for value in results) == 1
                and state["message_count"] == 2 and state["conversation_revision"] == 1
                and sum(task["status"] == "completed" for task in state["tasks"]) == 1
                and all(task["status"] != "running" for task in state["tasks"])
                and state["message_sequences"] == [0, 1]
            ),
            "outcomes": results, "state": state, "events": harness.recorder.events,
            "limit": "Two different tasks may both generate; conversation CAS prevents duplicate commits, not duplicate model charges",
        }
    finally:
        harness.gateway.release.set()
        for task in executions:
            if not task.done():
                task.cancel()
        await asyncio.gather(*executions, return_exceptions=True)
        harness.store.close()


async def transaction_case(directory, operation):
    """Mutate the real conversation after check_current but before task UPDATE."""
    harness = Harness(directory)
    fired = False
    try:
        row = await harness.plan()
        token = harness.repository.claim(harness.user, row["id"], row["revision"])

        def advance_conversation(connection, cursor, statement, parameters, context, executemany):
            nonlocal fired
            if fired or not statement.lstrip().upper().startswith("UPDATE ASSISTANT_TASKS"):
                return
            fired = True
            harness.recorder.add("conversation_advanced_after_precheck_before_task_update")
            harness.store.append_turn(harness.user, harness.cid, 0, "synthetic-concurrent-turn",
                                      {"status": "available", "answer": "other-answer"})

        event.listen(harness.store.engine, "before_cursor_execute", advance_conversation)
        try:
            if operation == "checkpoint":
                harness.repository.checkpoint(harness.user, row["id"], token,
                                              checkpoints={"synthetic_stale_checkpoint": True})
            elif operation == "complete":
                harness.repository.complete(harness.user, row["id"], token,
                                            {"status": "available", "answer": "synthetic-late-answer"})
            else:
                raise ValueError("Unknown operation")
            result = {"kind": "returned"}
        except AppError as error:
            result = {"kind": "rejected", "http_status": error.status}
        finally:
            event.remove(harness.store.engine, "before_cursor_execute", advance_conversation)
        state = harness.snapshot()
        return {
            "case": f"{operation}_conversation_changes_inside_transaction_window",
            "passed": (
                fired and result["kind"] == "rejected"
                and state["message_count"] == 2 and state["conversation_revision"] == 1
                and not state["late_answer_in_messages"]
                and state["tasks"][0]["status"] == "running"
                and state["tasks"][0]["checkpoint_keys"] == []
                and not state["tasks"][0]["has_result"]
            ),
            "outcome": result, "state": state, "events": harness.recorder.events,
            "injection": "SQLAlchemy before_cursor_execute hook advances a real second SQLite transaction; production SQL is unchanged",
        }
    finally:
        harness.store.close()


async def atomic_completion_case(directory):
    """Fail the real message insert after task/conversation UPDATEs; require rollback."""
    harness = Harness(directory)
    fired = False
    try:
        row = await harness.plan()
        token = harness.repository.claim(harness.user, row["id"], row["revision"])
        before = harness.snapshot()

        def fail_message_insert(connection, cursor, statement, parameters, context, executemany):
            nonlocal fired
            if not statement.lstrip().upper().startswith("INSERT INTO MESSAGES"):
                return
            fired = True
            harness.recorder.add("injected_message_insert_failure_after_task_and_conversation_update")
            raise RuntimeError("synthetic_message_insert_failure")

        event.listen(harness.store.engine, "before_cursor_execute", fail_message_insert)
        try:
            harness.repository.complete(harness.user, row["id"], token,
                                        {"status": "available", "answer": "synthetic-late-answer"})
            result = {"kind": "returned"}
        except RuntimeError:
            result = {"kind": "injected_failure"}
        finally:
            event.remove(harness.store.engine, "before_cursor_execute", fail_message_insert)
        after = harness.snapshot()
        return {
            "case": "message_insert_failure_rolls_back_task_and_conversation_completion",
            "passed": fired and result["kind"] == "injected_failure" and before == after,
            "outcome": result, "before": before, "state": after,
            "events": harness.recorder.events,
        }
    finally:
        harness.store.close()


async def claim_return_cancellation_case(directory):
    """Cancel after a real claim commits but before its worker returns the token."""
    harness = Harness(directory)
    committed = asyncio.Event()
    release = threading.Event()
    returned = threading.Event()
    execution = None
    loop = asyncio.get_running_loop()
    original_claim = harness.repository.claim

    def blocked_claim(*args):
        token = original_claim(*args)
        loop.call_soon_threadsafe(committed.set)
        release.wait(timeout=5)
        returned.set()
        return token

    try:
        row = await harness.plan()
        with patch.object(harness.repository, "claim", side_effect=blocked_claim):
            execution = asyncio.create_task(harness.assistant.execute(
                harness.user, row["id"], harness.body(row), callback=harness.callback
            ))
            await asyncio.wait_for(committed.wait(), 5)
            harness.recorder.add("real_claim_committed_worker_return_blocked")
            execution.cancel()
            harness.recorder.add("outer_request_canceled_during_claim_await")
            result = await outcome(execution)
            release.set()
            await asyncio.to_thread(returned.wait, 5)
            await asyncio.sleep(0.05)
        state = harness.snapshot()
        task = harness.repository.task(harness.user, row["id"])
        state["execution_token_present"] = task["token"] is not None
        return {
            "case": "cancel_after_claim_commit_before_worker_returns",
            "passed": (
                result["kind"] == "canceled"
                and task["status"] != "running" and task["token"] is None
                and state["model_calls"] == 0 and state["message_count"] == 0
            ),
            "outcome": result, "state": state, "events": harness.recorder.events,
            "injection": "Real SQLite claim commits; thread Event holds only the return before cancellation",
        }
    finally:
        release.set()
        if execution is not None and not execution.done():
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)
        await asyncio.to_thread(returned.wait, 5)
        harness.store.close()


async def watcher_nonreturning_gateway_case(directory):
    """A changed conversation must wake the outer call without waiting for its deadline."""
    harness = Harness(directory)
    execution = None
    try:
        # Initialize the real LangGraph runtime before the 0.4s budget; lazy
        # synchronous imports during its first invocation can consume a deadline.
        harness.health.mode = "demo"
        await harness.health._answer("BMI是什么")
        harness.health.mode = "live"
        row = await harness.plan()
        with patch("diabetes_platform.agents.health_assistant.TOTAL_SECONDS", 0.4):
            execution = asyncio.create_task(harness.assistant.execute(
                harness.user, row["id"], harness.body(row), callback=harness.callback
            ))
            await asyncio.wait_for(harness.gateway.entered.wait(), 5)
            await asyncio.to_thread(
                harness.store.append_turn, harness.user, harness.cid, 0,
                "synthetic-other-request", {"status": "available", "answer": "other-answer"}
            )
            harness.recorder.add("conversation_changed_gateway_will_not_return_until_outer_finishes")
            await asyncio.wait_for(harness.gateway.cancel_seen.wait(), 5)
            harness.recorder.add("watcher_cancellation_seen", outer_done=execution.done())
            result = await outcome(execution)
            harness.recorder.add("outer_finished_without_model_return", **result)
        state = harness.snapshot()
        return {
            "case": "watcher_invalidates_nonreturning_gateway_before_total_deadline",
            "passed": (
                result.get("http_status") == 409 and state["model_returns"] == 0
                and state["message_count"] == 2 and not state["late_answer_in_messages"]
                and state["tasks"][0]["status"] != "running"
            ),
            "outcome": result, "state": state, "events": harness.recorder.events,
            "injection": "Real conversation update; gateway keeps swallowing cancellation; total deadline shortened to 0.4s",
        }
    finally:
        harness.gateway.release.set()
        if execution is not None and not execution.done():
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)
        draining = list(harness.assistant._draining)
        if draining:
            await asyncio.gather(*draining, return_exceptions=True)
        harness.store.close()


async def run(output, *, audit_boundaries=False):
    output.mkdir(parents=True, exist_ok=False)
    cases = []
    if audit_boundaries:
        cases.append(await claim_return_cancellation_case(output / "claim_return_cancellation"))
        cases.append(await watcher_nonreturning_gateway_case(output / "watcher_nonreturning"))
    else:
        for action in ("forget", "cancel", "conversation_update", "request_cancel", "total_timeout"):
            cases.append(await late_reply_case(output / action, action))
        cases.append(await competing_tasks_case(output / "competing"))
        for operation in ("checkpoint", "complete"):
            cases.append(await transaction_case(output / operation, operation))
        cases.append(await atomic_completion_case(output / "atomic_completion"))
    report = {
        "status": "passed" if all(case["passed"] for case in cases) else "failed",
        "mode": "real_local_assistant_graph_and_repository_with_synthetic_noncooperative_gateway",
        "total": len(cases), "passed": sum(case["passed"] for case in cases), "cases": cases,
        "source_sha256": {
            str(path.relative_to(Path(__file__).resolve().parents[1])).replace("\\", "/"): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (
                Path(__file__).resolve(),
                Path(__file__).resolve().parents[1] / "diabetes_platform/agents/health_assistant.py",
                Path(__file__).resolve().parents[1] / "diabetes_platform/infrastructure/database/assistant.py",
            )
        },
        "limits": [
            "Synthetic accounts, records, evidence and model output; no real model calls or medical correctness claim",
            "Local SQLite concurrency; not multi-host database or distributed service verification",
            "Per-request consent and task cancellation only; no persistent cloud revocation registry",
            "Previously transmitted model input cannot be recalled by canceling a local task",
        ],
    }
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit-boundaries", action="store_true")
    args = parser.parse_args()
    report = asyncio.run(run(args.output, audit_boundaries=args.audit_boundaries))
    print(json.dumps({"status": report["status"], "total": report["total"], "passed": report["passed"]}))
    raise SystemExit(0 if report["status"] == "passed" else 1)


if __name__ == "__main__":
    main()
