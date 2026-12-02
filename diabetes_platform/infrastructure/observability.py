"""Opt-in Langfuse tracing. Never export text, identities, exceptions or tool arguments."""

import json
import logging
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from uuid import UUID

from diabetes_platform.core.request_context import request_id, run_id

logger = logging.getLogger(__name__)

_current = ContextVar("safe_model_observation", default=None)
_fields = {
    "status",
    "count",
    "candidate_count",
    "evidence_count",
    "history_count",
    "input_bytes",
    "trimmed",
    "prompt_sha256",
    "task",
    "model",
    "warning_count",
    "rerank",
    "mode",
    "attempt",
    "backend",
    "error_type",
    "queue_wait_ms",
    "active_calls",
    "waiting_calls",
    "concurrency",
    "stream_close_status",
    "stream_close_pending",
}
_statuses = {
    "completed",
    "failed",
    "canceled",
    "running",
    "disabled",
    "available",
    "unavailable",
    "demo_excerpt",
    "insufficient_evidence",
    "needs_clarification",
    "queued",
    "waiting_remote",
    "waiting_password",
    "interrupted",
    "planned",
    "waiting_consent",
    "invalidated",
}


def safe_metadata(values):
    result = {}
    for key, value in values.items():
        if key not in _fields:
            continue
        if key == "status" and value not in _statuses:
            continue
        if key == "stream_close_status" and value not in {
            "closed",
            "failed",
            "canceled",
            "caller_canceled",
            "timed_out",
        }:
            continue
        if key == "stream_close_pending" and type(value) is not bool:
            continue
        if isinstance(value, (bool, int)) or (
            isinstance(value, float) and math.isfinite(value)
        ):
            result[key] = value
        elif isinstance(value, str) and len(value) <= 128:
            # Only internally supplied enum/model/hash fields, never caller text.
            result[key] = value
    return result


class Observation:
    def __init__(self, handle=None, *, generation=False):
        self.handle = handle
        self.generation = generation
        self.status = None
        self.metadata = {}
        self.usage = {}

    def update(self, *, usage=None, **metadata):
        if metadata.get("status") in _statuses:
            self.status = metadata["status"]
        self.metadata.update(safe_metadata(metadata))
        if self.generation and usage:
            counts = {
                name: usage.get(source)
                for name, source in (
                    ("input", "prompt_tokens"),
                    ("output", "completion_tokens"),
                    ("total", "total_tokens"),
                )
            }
            self.usage = {
                name: count
                for name, count in counts.items()
                if type(count) is int and count >= 0
            }
        if self.handle is None:
            return
        values = {"metadata": dict(self.metadata)}
        if metadata.get("status") in {"failed", "unavailable"}:
            values.update(level="ERROR", status_message="operation_failed")
        if self.generation and metadata.get("model"):
            values["model"] = metadata["model"]
        if self.usage:
            values["usage_details"] = self.usage
        try:
            self.handle.update(**values)
        except Exception:  # noqa: BLE001 - External SDK isolation; never log its raw exception.
            logger.warning("Telemetry update unavailable")


class Observability:
    def __init__(self, settings=None, *, client=None):
        self.client = client
        self.enabled = client is not None or bool(
            getattr(settings, "langfuse_enabled", False)
        )
        if self.enabled and self.client is None:
            from langfuse import Langfuse

            self.client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key,
                base_url=settings.langfuse_base_url,
                timeout=2,
                flush_at=16,
                flush_interval=5,
                # Defense in depth if SDK integrations ever introduce content fields.
                mask=lambda *, data: (
                    safe_metadata(data)
                    if isinstance(data, dict)
                    else "[content omitted]"
                ),
                should_export_span=lambda span: span.name.startswith(
                    ("qa.", "retrieval.", "llm.", "ingestion.")
                ),
            )

    @contextmanager
    def span(self, name, *, generation=False, **metadata):
        started = time.perf_counter()
        manager = None
        handle = None
        if self.client is not None:
            try:
                manager = self.client.start_as_current_observation(
                    name=name,
                    as_type="generation" if generation else "span",
                    metadata=safe_metadata(metadata),
                    **(
                        {"model": metadata["model"]}
                        if generation and metadata.get("model")
                        else {}
                    ),
                )
                handle = manager.__enter__()
            except Exception:  # noqa: BLE001 - External SDK isolation.
                manager = None
                logger.warning("Telemetry span unavailable")
        observation = Observation(handle, generation=generation)
        token = _current.set(observation)
        try:
            yield observation
        except BaseException as error:
            observation.update(
                status="canceled"
                if type(error).__name__ == "CancelledError"
                else "failed",
                error_type=type(error).__name__,
            )
            raise
        finally:
            _current.reset(token)
            if manager is not None:
                try:
                    # Never let the SDK record a raw exception (may include personal data).
                    manager.__exit__(None, None, None)
                except Exception:  # noqa: BLE001 - External SDK cleanup boundary.
                    logger.warning("Telemetry span close unavailable")
            # Local tracing works even with Langfuse disabled. Only bounded,
            # internally named operations and numeric/enum metadata are logged.
            if (
                name.startswith(("qa.", "retrieval.", "llm.", "ingestion."))
                and len(name) <= 80
            ):
                identities = {}
                for key, value in (
                    ("request_id", request_id.get()),
                    ("run_id", run_id.get()),
                ):
                    try:
                        identities[key] = str(UUID(value))
                    except (ValueError, TypeError, AttributeError):
                        pass
                logger.info(
                    "operation %s",
                    json.dumps(
                        {
                            "operation": name,
                            "duration_ms": round(
                                (time.perf_counter() - started) * 1000, 3
                            ),
                            "status": observation.status or "completed",
                            "metadata": observation.metadata,
                            "usage": observation.usage,
                            **identities,
                        },
                        ensure_ascii=False,
                        allow_nan=False,
                    ),
                )

    def close(self):
        if self.client is not None:
            try:
                self.client.shutdown()
            except Exception:  # noqa: BLE001 - External SDK shutdown boundary.
                logger.warning("Telemetry shutdown unavailable")


NO_OBSERVABILITY = Observability()


def annotate(**values):
    observation = _current.get()
    if observation is not None:
        observation.update(**values)


def traced(name, *, generation=False):
    """Decorator deliberately never captures arguments, return bodies or exceptions."""

    def decorate(function):
        @wraps(function)
        async def wrapped(self, *args, **kwargs):
            observer = getattr(self, "observer", None)
            if observer is None:
                observer = getattr(
                    getattr(self, "health", None), "observer", NO_OBSERVABILITY
                )
            with observer.span(name, generation=generation) as observation:
                result = await function(self, *args, **kwargs)
                metadata = {"status": observation.status or "completed"}
                if isinstance(result, dict):
                    value = result.get("result")
                    if not isinstance(value, dict):
                        value = result
                    metadata["status"] = value.get("status", "completed")
                    if "sources" in result:
                        metadata["evidence_count"] = len(result["sources"])
                    if "candidates" in result:
                        metadata["candidate_count"] = len(result["candidates"])
                observation.update(**metadata)
                return result

        return wrapped

    return decorate
