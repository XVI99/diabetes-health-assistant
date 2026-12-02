# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Bounded, non-billable HTTP readiness/concurrency smoke. No questionnaires or model calls."""

import argparse
import asyncio
import json
import statistics
import time

import httpx


async def check(base):
    timings = []
    semaphore = asyncio.Semaphore(4)
    async with httpx.AsyncClient(base_url=base, timeout=10, trust_env=False, follow_redirects=False) as client:
        for path in ("/health", "/ready", "/api/status", "/console"):
            result = await client.get(path)
            result.raise_for_status()

        async def probe():
            async with semaphore:
                started = time.perf_counter()
                result = await client.get("/api/assessment/schema")
                result.raise_for_status()
                assert len(result.json()["fields"]) == 16
                assert result.headers.get("X-Request-ID")
                timings.append(time.perf_counter() - started)

        await asyncio.gather(*(probe() for _ in range(20)))
    return {
        "requests": 20,
        "concurrency": 4,
        "scope": "local_non_model_schema_smoke_not_capacity_benchmark",
        "mean_seconds": statistics.mean(timings),
        "max_seconds": max(timings),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:5001")
    print(json.dumps(asyncio.run(check(parser.parse_args().url)), indent=2))
