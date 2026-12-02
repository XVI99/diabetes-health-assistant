"""Typed, bounded tools. Identity and granted scopes stay in trusted closures."""

import asyncio
import copy
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from diabetes_platform.core.errors import AppError
from diabetes_platform.schemas.personal_analytics import PersonalAnalysisPlan


class AnalysisArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: PersonalAnalysisPlan


class QuestionArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=500)


class AnalysisOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str
    record_count: int = Field(ge=0, strict=True)
    metric: str | None
    plan: dict | None
    groups: list
    comparison: dict | None
    basis: Literal["validated_personal_records_not_medical_causality"]


class MemoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    kind: Literal["exercise", "diet", "answer_style", "goal"]
    content: str
    version: int = Field(ge=1)


class MemoryOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)
    items: list[MemoryItem]
    selection: dict


class AnswerOutput(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: Literal[
        "available",
        "demo_excerpt",
        "needs_clarification",
        "insufficient_evidence",
        "unavailable",
    ]
    answer: str
    evidence: list


@dataclass(frozen=True)
class ToolSpec:
    name: str
    arguments: type[BaseModel]
    output: type[BaseModel]
    handler: Callable[[BaseModel], Awaitable[Any]]
    timeout_seconds: float = 30
    max_attempts: int = 1
    retry_safe: bool = False

    def __post_init__(self):
        if self.timeout_seconds <= 0 or not 1 <= self.max_attempts <= 3:
            raise ValueError("Invalid tool policy")
        if self.max_attempts > 1 and not self.retry_safe:
            raise ValueError("Retries require an explicit idempotent/read-only policy")


@dataclass
class ToolResult:
    ok: bool
    data: dict | None
    code: str
    attempts: int
    elapsed_ms: float
    reused: bool = False
    retryable: bool = False

    def metadata(self, name):
        return {
            "tool": name,
            "ok": self.ok,
            "code": self.code,
            "attempts": self.attempts,
            "elapsed_ms": self.elapsed_ms,
            "reused": self.reused,
            "retryable": self.retryable,
        }


class ToolRegistry:
    def __init__(self):
        self.tools = {}

    def register(self, spec):
        if spec.name in self.tools:
            raise ValueError("Duplicate tool name")
        self.tools[spec.name] = spec

    def schemas(self):
        return [
            {"name": name, "parameters": spec.arguments.model_json_schema()}
            for name, spec in self.tools.items()
        ]


class ToolRuntime:
    """One execution's budget/cache; never shared between owners or tasks.

    A local timeout does not prove a remote operation stopped. Paid generation
    has no automatic retry. Late tasks are drained and cannot commit because
    the caller revalidates its execution token before using returned data.
    """

    def __init__(
        self, registry, *, max_calls=6, total_seconds=100, gate=None, observer=None
    ):
        if max_calls < 1 or total_seconds <= 0:
            raise ValueError("Invalid execution budget")
        self.registry, self.max_calls = registry, max_calls
        self.deadline = time.monotonic() + total_seconds
        self.gate, self.observer = gate, observer
        self.calls = 0
        self.cache, self.call_ids, self.journal = {}, {}, []
        self.draining = set()
        self._invoke_lock = asyncio.Lock()

    def _drain(self, task):
        self.draining.discard(task)
        with suppress(BaseException):
            task.result()

    async def _bounded(self, operation, seconds):
        task = asyncio.create_task(operation)
        try:
            done, _ = await asyncio.wait({task}, timeout=seconds)
            if not done:
                raise TimeoutError
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                self.draining.add(task)
                task.add_done_callback(self._drain)

    async def _check_gate(self):
        if self.gate:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            await self._bounded(self.gate(), remaining)

    async def invoke(self, name, parameters, *, call_id=None):
        # These three owner-scoped tools run serially. Concurrent duplicate
        # submissions must not both pass the cache check before either finishes.
        async with self._invoke_lock:
            try:
                return await self._invoke(name, parameters, call_id=call_id)
            except asyncio.CancelledError:
                result = ToolResult(False, None, "canceled", 0, 0.0, False, False)
                self.journal.append(result.metadata(name))
                raise
            except TimeoutError:
                result = ToolResult(
                    False, None, "budget_exhausted", 0, 0.0, False, False
                )
                self.journal.append(result.metadata(name))
                return result
            except AppError as error:
                code = {
                    403: "permission_denied",
                    404: "not_found",
                    409: "stale_state",
                    422: "invalid_arguments",
                    429: "overloaded",
                    504: "timeout",
                }.get(error.status, "dependency_unavailable")
                result = ToolResult(False, None, code, 0, 0.0, False, False)
                self.journal.append(result.metadata(name))
                return result

    async def _invoke(self, name, parameters, *, call_id=None):
        started = time.monotonic()

        def finish(ok, code, *, data=None, attempts=0, reused=False, retryable=False):
            value = ToolResult(
                ok,
                data,
                code,
                attempts,
                round((time.monotonic() - started) * 1000, 3),
                reused,
                retryable,
            )
            self.journal.append(value.metadata(name))
            return value

        spec = self.registry.tools.get(name)
        if spec is None:
            return finish(False, "unknown_tool")
        try:
            arguments = spec.arguments.model_validate(parameters)
        except ValidationError:
            return finish(False, "invalid_arguments")
        key = (
            name
            + ":"
            + hashlib.sha256(
                json.dumps(
                    arguments.model_dump(mode="json"),
                    sort_keys=True,
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
        )
        if call_id is not None:
            if call_id in self.call_ids and self.call_ids[call_id] != key:
                return finish(False, "call_id_conflict")
            self.call_ids[call_id] = key
        if time.monotonic() >= self.deadline:
            return finish(False, "budget_exhausted")
        await self._check_gate()
        if key in self.cache:
            # Serialize/validate again to avoid returning a mutable cached object.
            data = spec.output.model_validate(self.cache[key]).model_dump(mode="json")
            return finish(True, "completed", data=data, reused=True)
        for attempt in range(1, spec.max_attempts + 1):
            remaining = self.deadline - time.monotonic()
            if remaining <= 0 or self.calls >= self.max_calls:
                return finish(False, "budget_exhausted", attempts=attempt - 1)
            await self._check_gate()
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                return finish(False, "budget_exhausted", attempts=attempt - 1)
            self.calls += 1
            manager = (
                self.observer.span("qa.tool." + name, attempt=attempt)
                if self.observer
                else None
            )
            observation = manager.__enter__() if manager else None
            try:
                data = await self._bounded(
                    spec.handler(arguments), min(remaining, spec.timeout_seconds)
                )
                data = spec.output.model_validate(data).model_dump(mode="json")
                await self._check_gate()
                self.cache[key] = copy.deepcopy(data)
                if observation:
                    observation.update(status="completed")
                return finish(True, "completed", data=data, attempts=attempt)
            except asyncio.CancelledError:
                if observation:
                    observation.update(status="canceled")
                raise
            except (TimeoutError, AppError) as error:
                status = getattr(error, "status", 504)
                code = {
                    403: "permission_denied",
                    404: "not_found",
                    409: "stale_state",
                    422: "invalid_arguments",
                    429: "overloaded",
                    504: "timeout",
                }.get(status, "dependency_unavailable")
                retryable = spec.retry_safe and status in {503, 504}
                if observation:
                    observation.update(status="failed", error_type=code)
                if not retryable or attempt == spec.max_attempts:
                    return finish(False, code, attempts=attempt, retryable=retryable)
            except ValidationError:
                if observation:
                    observation.update(status="failed", error_type="invalid_output")
                return finish(False, "invalid_output", attempts=attempt)
            except Exception:  # noqa: BLE001 - isolate tool/plugin errors without exporting their body
                if observation:
                    observation.update(status="failed", error_type="internal_error")
                return finish(False, "internal_error", attempts=attempt)
            finally:
                if manager:
                    manager.__exit__(None, None, None)
        raise AssertionError("unreachable")
