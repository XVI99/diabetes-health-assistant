"""Measure actual loopback HTTP prediction latency; never calls the advice endpoint."""

import argparse
import asyncio
import hashlib
import json
import platform
import random
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from scripts.benchmark_metrics import latency_summary

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "doc/配套数据/扩展数据_v2/questionnaire/valid_cases.jsonl"


def load_cases(path):
    from diabetes_platform.schemas.health import PredictionRequest

    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        request = PredictionRequest.model_validate(
            {key: row["request"][key] for key in ("features", "confirmed")}
        )
        cases.append({"id": row["id"], "request": request.model_dump()})
    if not cases:
        raise ValueError("Empty questionnaire case set")
    return cases


async def run(args):
    endpoint = urlsplit(args.url)
    if (
        endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}
        or endpoint.username
        or endpoint.password
    ):
        raise ValueError("This benchmark targets an owned loopback service only")
    if not 100 <= args.requests <= 100000 or not 0 <= args.warmup <= 1000:
        raise ValueError("Use 100..100000 measured requests and 0..1000 warmups")
    if not args.concurrency or any(not 1 <= value <= 16 for value in args.concurrency):
        raise ValueError("Concurrency must be between 1 and 16")
    if len(set(args.concurrency)) != len(args.concurrency):
        raise ValueError("Concurrency profiles must be unique")
    cases = load_cases(args.cases)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "inputs.json").write_text(
        json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    records, profiles = [], []
    expected_model = None
    limits = httpx.Limits(
        max_connections=max(args.concurrency),
        max_keepalive_connections=max(args.concurrency),
    )
    with (args.output / "requests.jsonl").open("w", encoding="utf-8") as log:
        async with httpx.AsyncClient(
            base_url=args.url, timeout=30, trust_env=False, limits=limits
        ) as client:
            ready = await client.get("/api/status")
            ready.raise_for_status()
            if not ready.json()["predictor_ready"]:
                raise RuntimeError("The real classifier is not ready")

            async def send(case, concurrency, sequence, measured):
                nonlocal expected_model
                started = time.perf_counter()
                row = {
                    "concurrency": concurrency,
                    "sequence": sequence,
                    "case_id": case["id"],
                    "measured": measured,
                }
                try:
                    response = await client.post(
                        "/api/prediction", json=case["request"]
                    )
                    row["elapsed_ms"] = (time.perf_counter() - started) * 1000
                    row["http_status"] = response.status_code
                    response.raise_for_status()
                    body = response.json()
                    prediction = body["prediction"]
                    if (
                        set(prediction["features"]) != set(case["request"]["features"])
                        or prediction["features"] != case["request"]["features"]
                    ):
                        raise ValueError(
                            "The response does not match the input features"
                        )
                    if (
                        not 0 <= prediction["score"] <= 1
                        or len(body["questionnaire"]) != 16
                    ):
                        raise ValueError("Invalid classifier response")
                    if expected_model is None:
                        expected_model = prediction["model_version"]
                    if prediction["model_version"] != expected_model:
                        raise ValueError("Classifier changed during the experiment")
                    row.update(
                        ok=True,
                        score=prediction["score"],
                        model_version=prediction["model_version"],
                        schema_version=prediction["schema_version"],
                    )
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                    row.setdefault("elapsed_ms", (time.perf_counter() - started) * 1000)
                    row.update(ok=False, error_class=type(error).__name__)
                log.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                log.flush()
                records.append(row)
                return row

            for sequence in range(args.warmup):
                row = await send(cases[sequence % len(cases)], 1, sequence, False)
                if not row["ok"]:
                    raise RuntimeError("Warmup failed; inspect requests.jsonl")

            for concurrency in args.concurrency:
                randomizer = random.Random(args.seed)
                inputs = [randomizer.choice(cases) for _ in range(args.requests)]
                started = time.perf_counter()

                async def worker(offset, requests=inputs, width=concurrency):
                    for index in range(offset, len(requests), width):
                        await send(requests[index], width, index, True)

                await asyncio.gather(*(worker(offset) for offset in range(concurrency)))
                duration = time.perf_counter() - started
                rows = [
                    row
                    for row in records
                    if row["measured"] and row["concurrency"] == concurrency
                ]
                failures = [row for row in rows if not row["ok"]]
                profile = {
                    "concurrency": concurrency,
                    "requests": len(rows),
                    "failures": len(failures),
                    "failure_rate": len(failures) / len(rows),
                    "duration_seconds": duration,
                    "observed_requests_per_second": len(rows) / duration,
                    "latency_all_requests": latency_summary(
                        [row["elapsed_ms"] for row in rows]
                    ),
                }
                profiles.append(profile)
                print(
                    json.dumps(
                        {
                            "profile_completed": concurrency,
                            "requests": len(rows),
                            "failed": len(failures),
                            "p95_ms": round(profile["latency_all_requests"]["p95"], 3),
                        }
                    ),
                    flush=True,
                )
    report = {
        "status": "passed"
        if not any(row["failures"] for row in profiles)
        else "failed",
        "created_at": datetime.now(UTC).isoformat(),
        "scope": "real_single_process_loopback_HTTP_Pydantic_classifier_and_serialization_no_LLM",
        "endpoint": "/api/prediction",
        "server_url": args.url,
        "environment": {"os": platform.platform(), "python": platform.python_version()},
        "warmup_excluded": args.warmup,
        "input_cases": len(cases),
        "input_kind": "existing_synthetic_contract_cases_not_patient_records",
        "case_file_sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        "model_version": expected_model,
        "seed": args.seed,
        "load_model": "closed_loop_no_think_time",
        "profiles": profiles,
        "limits": [
            "CPU model is preloaded; startup and weight loading are excluded",
            "Loopback client and server share one host",
            "This is not assessment-plus-cloud-advice latency or open-loop production capacity",
        ],
    }
    (args.output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:5001")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument(
        "--requests",
        type=int,
        default=1000,
        help="Measured requests per concurrency profile",
    )
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 4, 8])
    parser.add_argument("--warmup", type=int, default=50)
    parser.add_argument("--seed", type=int, default=20261024)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="A new directory; previous evidence is never overwritten",
    )
    arguments = parser.parse_args()
    result = asyncio.run(run(arguments))
    if result["status"] != "passed":
        raise SystemExit(1)
