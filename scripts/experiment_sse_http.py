"""Exercise production SSE over real loopback HTTP with synthetic model streams.

A separate Uvicorn process serves only the harness endpoints, never the user's
database. An explicit ASGI send delay simulates constrained bandwidth; the client
also reads slowly. Reports distinguish this from real cloud-model performance.
"""

import argparse
import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from contextvars import ContextVar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._experiment_processes import stop_process_tree

CASE = ContextVar("sse_experiment_case", default=None)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def create_harness():
    from fastapi import FastAPI, Request

    from diabetes_platform.api import streaming

    app = FastAPI()
    cases = {}

    class MeasuredQueue(asyncio.Queue):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.case = CASE.get()
            self.metrics = cases[self.case]
            self.metrics["queue_capacity"] = self.maxsize

        async def put(self, item):
            start = time.monotonic()
            was_full = self.full()
            await super().put(item)
            elapsed = time.monotonic() - start
            self.metrics["max_queue_depth"] = max(self.metrics["max_queue_depth"], self.qsize())
            self.metrics["put_wait_seconds_max"] = max(self.metrics["put_wait_seconds_max"], elapsed)
            if was_full:
                self.metrics["full_queue_wait_count"] += 1

    class AsyncioProbe:
        # Keep instrumentation local to the streaming module, not asyncio globally.
        Queue = MeasuredQueue

        def __getattr__(self, name):
            return getattr(asyncio, name)

    streaming.asyncio = AsyncioProbe()

    class SlowSend:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            async def slowed(message):
                if scope.get("path") == "/stream/slow" and message["type"] == "http.response.body":
                    await asyncio.sleep(0.012)
                await send(message)

            await self.app(scope, receive, slowed)

    app.add_middleware(SlowSend)

    @app.get("/health")
    async def health():
        return {"status": "ready"}

    @app.get("/status/{case}")
    async def status(case: str):
        return cases.get(case, {})

    @app.post("/stream/{case}")
    async def stream(case: str, request: Request):
        if case not in {"slow", "disconnect", "failure"}:
            return {"error": "unsupported fixture"}
        CASE.set(case)
        state = cases[case] = {
            "active": True, "finished": False, "cancelled": False,
            "model_stream_closed": False, "max_queue_depth": 0,
            "full_queue_wait_count": 0, "put_wait_seconds_max": 0,
            "emitted_deltas": 0, "generated_deltas": 0,
        }

        async def model_stream():
            try:
                count = 72 if case == "slow" else 10000
                for index in range(count):
                    if case == "disconnect":
                        await asyncio.sleep(0.01)
                    state["generated_deltas"] += 1
                    yield {"index": index, "text": "合成" * (16384 if case == "slow" else 5)}
            finally:
                state["model_stream_closed"] = True

        async def operation(emit):
            source = model_stream()
            try:
                await emit("progress", {"node": "synthetic_generation", "status": "running"})
                async for value in source:
                    await emit("delta", value)
                    state["emitted_deltas"] += 1
                    if case == "failure":
                        raise ValueError("synthetic-internal-detail-must-not-be-exported")
                return {"status": "fixture_complete", "answer": "合成流完成，不代表医学回答。"}
            except asyncio.CancelledError:
                state["cancelled"] = True
                raise
            finally:
                await source.aclose()
                state["active"] = False
                state["finished"] = True

        return streaming.answer_stream(request, operation)

    return app


def serve(output):
    import uvicorn

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)
    port = sock.getsockname()[1]
    write_json(output / "server.json", {"pid": os.getpid(), "port": port})
    server = uvicorn.Server(uvicorn.Config(create_harness(), log_level="warning", access_log=False))
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()


async def exercise(base_url):
    import httpx

    checks, captured, states = {}, {}, {}
    async with httpx.AsyncClient(base_url=base_url, timeout=20, trust_env=False) as client:
        async def collect(case, *, stop_after_delta=False):
            events = []
            start = time.monotonic()
            async with client.stream("POST", "/stream/" + case) as response:
                response.raise_for_status()
                checks[case + "_uses_sse"] = response.headers.get("content-type", "").startswith("text/event-stream")
                event_name = None
                async for line in response.aiter_lines():
                    if line.startswith("event: "):
                        event_name = line[7:]
                    elif line.startswith("data: "):
                        data = json.loads(line[6:])
                        # Preserve timing and index, but not repeated 98KiB payloads.
                        event = {"event": event_name, "elapsed_seconds": time.monotonic() - start}
                        if event_name == "delta":
                            event.update(index=data["index"], text_bytes=len(data["text"].encode()))
                        else:
                            event["data"] = data
                        events.append(event)
                        if stop_after_delta and event_name == "delta":
                            break
                        if case == "slow":
                            await asyncio.sleep(0.008)
            return events

        captured["slow"] = await collect("slow")
        states["slow"] = (await client.get("/status/slow")).json()
        slow_events = [item["event"] for item in captured["slow"]]
        checks["slow_has_ready_and_final"] = slow_events[0] == "ready" and slow_events[-1] == "final"
        checks["slow_received_all_deltas_in_order"] = [item["index"] for item in captured["slow"] if item["event"] == "delta"] == list(range(72))
        checks["slow_queue_is_bounded_at_32"] = states["slow"]["queue_capacity"] == 32 and states["slow"]["max_queue_depth"] <= 32
        checks["slow_producer_observed_backpressure"] = states["slow"]["full_queue_wait_count"] > 0 and states["slow"]["put_wait_seconds_max"] > 0.005
        checks["slow_source_closed"] = states["slow"]["model_stream_closed"] and not states["slow"]["active"]

        captured["disconnect"] = await collect("disconnect", stop_after_delta=True)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            states["disconnect"] = (await client.get("/status/disconnect")).json()
            if states["disconnect"].get("finished"):
                break
            await asyncio.sleep(0.05)
        disconnected = states["disconnect"]
        checks["real_client_disconnect_cancels_operation"] = disconnected["cancelled"] and disconnected["finished"]
        checks["disconnect_closes_model_source_and_releases_task"] = disconnected["model_stream_closed"] and not disconnected["active"]
        generated_at_close = disconnected["generated_deltas"]
        await asyncio.sleep(0.1)
        later = (await client.get("/status/disconnect")).json()
        checks["disconnected_source_does_not_keep_producing"] = later["generated_deltas"] == generated_at_close

        captured["failure"] = await collect("failure")
        states["failure"] = (await client.get("/status/failure")).json()
        failure_events = [item["event"] for item in captured["failure"]]
        checks["failure_retracts_draft_and_emits_error"] = failure_events == ["ready", "progress", "delta", "reset", "error"]
        checks["failure_has_no_final"] = "final" not in failure_events
        checks["internal_exception_detail_is_not_exported"] = "synthetic-internal-detail" not in json.dumps(captured["failure"])
        checks["failed_source_closed"] = states["failure"]["model_stream_closed"] and not states["failure"]["active"]
    return checks, captured, states


def run_experiment(output):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    process = None
    log = (output / "server.log").open("w", encoding="utf-8")
    try:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--serve", "--output", str(output)],
            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )
        import httpx

        deadline = time.monotonic() + 25
        base_url = None
        with httpx.Client(timeout=0.5, trust_env=False) as probe:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"SSE harness exited with {process.returncode}")
                if (output / "server.json").exists():
                    value = json.loads((output / "server.json").read_text(encoding="utf-8"))
                    base_url = "http://127.0.0.1:" + str(value["port"])
                    try:
                        if probe.get(base_url + "/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                time.sleep(0.03)
            else:
                raise TimeoutError("SSE harness did not start")
        checks, captured, states = asyncio.run(exercise(base_url))
        report = {
            "status": "passed" if checks and all(checks.values()) else "failed",
            "scope": "production_answer_stream_real_loopback_http_separate_uvicorn_process_synthetic_source",
            "checks": checks, "events": captured, "server_state": states,
            "injected_send_delay_seconds": 0.012,
            "client_read_delay_seconds": 0.008,
            "source_sha256": {
                name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                for name in ("diabetes_platform/api/streaming.py", "scripts/experiment_sse_http.py", "scripts/_experiment_processes.py")
            },
            "limits": [
                "Uses the production answer_stream helper, not the full authenticated application or a real cloud model.",
                "Slow path combines a real HTTP slow reader with an explicitly injected ASGI send delay; it is not a network throughput benchmark.",
                "Synthetic async generator closure proves cancellation propagation in this harness; external provider cancellation/billing is not claimed.",
                "Does not prove forced termination of synchronous work already running in a thread.",
            ],
        }
        write_json(output / "report.json", report)
        return report
    finally:
        if process is not None and process.poll() is None:
            stop_process_tree(process)
        log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        serve(args.output.resolve())
        return 0
    report = run_experiment(args.output)
    print(json.dumps({"status": report["status"], "checks": report["checks"]}, ensure_ascii=False))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
