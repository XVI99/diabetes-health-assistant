"""Opt-in live HTTP verification of retrieval, reranking and real answer deltas."""

import argparse
import json
import time
from pathlib import Path

import httpx


def verify(args):
    if not args.allow_live:
        raise SystemExit(
            "This check calls the configured model; pass --allow-live explicitly"
        )
    with httpx.Client(base_url=args.url, trust_env=False, timeout=180) as client:
        for attempt in range(120):
            try:
                if client.get("/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("Application not ready")
        print("application_ready", flush=True)
        notice = client.get("/api/qa/disclosure").json()
        consent = {"accepted": True, "notice_id": notice["notice_id"], "scopes": ["question"]}
        clarify = client.post("/api/qa", json={"question": "这个指标是什么意思？", "model_consent": consent})
        clarify.raise_for_status()
        assert clarify.json()["status"] == "needs_clarification"
        started = time.monotonic()
        events, first_delta, final = [], None, None
        with client.stream(
            "POST",
            "/api/qa/stream",
            json={
                "question": "糖尿病问卷模型分数能直接用于确诊吗？需要怎样理解这个分数？",
                "use_web": True,
                "model_consent": consent,
            },
        ) as response:
            response.raise_for_status()
            event = None
            for line in response.iter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                    events.append(
                        {
                            "event": event,
                            "data": data,
                            "elapsed_seconds": round(time.monotonic() - started, 3),
                        }
                    )
                    if event == "delta" and first_delta is None:
                        first_delta = time.monotonic() - started
                    if event == "final":
                        final = data
        report = {
            "status": "failed",
            "synthetic_question": True,
            "clarification": clarify.json(),
            "events": events,
            "first_delta_seconds": first_delta,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "final": final,
        }
        if final:
            report["model_answer_available"] = final["status"] == "available"
            report["real_stream_has_deltas"] = first_delta is not None
            report["rerank_completed"] = (
                final.get("retrieval", {}).get("rerank") == "completed"
            )
            report["external_search_status"] = next(
                (
                    row
                    for row in final.get("retrieval", {}).get("routes", [])
                    if row["name"] == "mcp_web_search"
                ),
                None,
            )
            report["status"] = (
                "passed"
                if all(
                    report[key]
                    for key in (
                        "model_answer_available",
                        "real_stream_has_deltas",
                        "rerank_completed",
                    )
                )
                else "failed"
            )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    key: report[key]
                    for key in ("status", "first_delta_seconds", "elapsed_seconds")
                }
            ),
            flush=True,
        )
        if report["status"] != "passed":
            raise SystemExit("Live QA verification failed; inspect the report")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:5001")
    parser.add_argument("--allow-live", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/rag-query-upgrade/live-validation.json"),
    )
    verify(parser.parse_args())
