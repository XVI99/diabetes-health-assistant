import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from diabetes_platform.infrastructure.observability import (
    Observability,
    annotate,
    traced,
)


class RecordingClient:
    def __init__(self):
        self.events = []

    @contextmanager
    def start_as_current_observation(self, **kwargs):
        self.events.append(kwargs)
        yield SimpleNamespace(update=lambda **values: self.events.append(values))


def test_traces_never_capture_personal_arguments_results_or_exception_messages():
    client = RecordingClient()

    class Service:
        observer = Observability(client=client)

        @traced("qa.answer")
        async def answer(self, question):
            annotate(
                count=2, question=question, owner_id="private-user", history=[question]
            )
            return {"status": "available", "answer": question}

    secret = "个人问卷BMI29.1及完整病历"
    assert asyncio.run(Service().answer(secret))["answer"] == secret
    with pytest.raises(ValueError), Service.observer.span("qa.generate"):
        raise ValueError(secret)
    recorded = json.dumps(client.events, ensure_ascii=False)
    assert secret not in recorded and "private-user" not in recorded
    assert '"count": 2' in recorded
    assert any(row.get("level") == "ERROR" for row in client.events)


def test_telemetry_failure_cannot_change_results_or_swallow_cancellation():
    class Broken:
        def start_as_current_observation(self, **kwargs):
            raise OSError("unreachable")

    observer = Observability(client=Broken())
    with observer.span("qa.answer"):
        annotate(count=1)
    with pytest.raises(asyncio.CancelledError), observer.span("qa.answer"):
        raise asyncio.CancelledError


def test_local_trace_correlates_requests_without_exporting_private_text(caplog):
    from diabetes_platform.core.request_context import request_id

    observer = Observability()
    trace = str(uuid4())
    token = request_id.set(trace)
    try:
        with (
            caplog.at_level(
                "INFO", logger="diabetes_platform.infrastructure.observability"
            ),
            observer.span("qa.answer"),
        ):
            annotate(
                question="never-log-private-health", status="never-log-private-status"
            )
            with observer.span("llm.generate", generation=True):
                annotate(
                    usage={
                        "prompt_tokens": 5,
                        "completion_tokens": 2,
                        "total_tokens": 7,
                    }
                )
                annotate(queue_wait_ms=2.5, status="completed")
                annotate(stream_close_status="timed_out", stream_close_pending=True)
    finally:
        request_id.reset(token)
    messages = [
        row.getMessage()
        for row in caplog.records
        if row.getMessage().startswith("operation ")
    ]
    rows = [json.loads(message.removeprefix("operation ")) for message in messages]
    assert {row["operation"] for row in rows} == {"qa.answer", "llm.generate"}
    assert all(row["request_id"] == trace and row["duration_ms"] >= 0 for row in rows)
    assert (
        next(row for row in rows if row["operation"] == "llm.generate")["usage"][
            "total"
        ]
        == 7
    )
    assert "never-log-private" not in json.dumps(rows)
    assert (
        next(row for row in rows if row["operation"] == "llm.generate")["metadata"][
            "stream_close_status"
        ]
        == "timed_out"
    )


def test_real_langfuse_sdk_exports_nested_spans_usage_and_no_raw_content():
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    sdk = Langfuse(
        public_key="pk-isolated-" + uuid4().hex,
        secret_key="test-only",
        base_url="http://127.0.0.1:1",
        tracer_provider=TracerProvider(),
        span_exporter=exporter,
    )
    observer = Observability(client=sdk)
    try:
        with observer.span("qa.answer"):
            with observer.span("llm.generate", generation=True):
                annotate(
                    model="openai/test-model",
                    usage={
                        "prompt_tokens": 10,
                        "completion_tokens": 4,
                        "total_tokens": 14,
                    },
                    prompt_sha256="a" * 64,
                )
                annotate(status="completed")
            with pytest.raises(ValueError), observer.span("qa.verify"):
                raise ValueError("never-export-private-record")
        sdk.flush()
        spans = {span.name: span for span in exporter.get_finished_spans()}
        assert {"qa.answer", "llm.generate", "qa.verify"} <= spans.keys()
        assert (
            spans["llm.generate"].parent.span_id == spans["qa.answer"].context.span_id
        )
        generated = json.dumps(dict(spans["llm.generate"].attributes))
        assert "test-model" in generated and "14" in generated
        assert "a" * 64 in generated  # final status updates retain earlier metadata
        all_exported = "".join(span.to_json() for span in spans.values())
        assert "never-export-private-record" not in all_exported
        assert "exception.message" not in all_exported
    finally:
        observer.close()
