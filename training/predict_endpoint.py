# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Pre-release held-out comparison against a separately started, authorized vLLM endpoint."""

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from training.contracts import canonical, checkpoint_digest, digest_bytes


async def predict(args):
    parsed = urlsplit(args.url)
    if (
        not args.confirm_authorized
        or parsed.username
        or parsed.password
        or not (
            parsed.scheme == "https"
            or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"})
        )
    ):
        raise ValueError("confirm authorized endpoint and data; remote transport requires HTTPS")
    key = os.getenv("EXTRACT_EVAL_API_KEY", "")
    if not key or args.output.exists():
        raise ValueError("configure EXTRACT_EVAL_API_KEY in this process and use a new output")
    raw = args.test.read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    outputs = []
    async with httpx.AsyncClient(timeout=60, trust_env=False, follow_redirects=False) as client:
        for row in rows:
            started = time.perf_counter()
            response = await client.post(
                args.url.rstrip("/") + "/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": args.served_model,
                    "messages": row["prompt"],
                    "temperature": 0,
                    "max_tokens": 1024,
                    "response_format": {"type": "json_object"},
                    "chat_template_kwargs": {"enable_thinking": False},
                },
            )
            if not response.is_success:
                raise ValueError(f"evaluation endpoint HTTP {response.status_code}; no automatic retry")
            outputs.append(
                {
                    "id": row["id"],
                    "output": response.json()["choices"][0]["message"]["content"],
                    "seconds": time.perf_counter() - started,
                }
            )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        canonical(
            {
                "test_sha256": digest_bytes(raw),
                "base": checkpoint_digest(args.base_checkpoint),
                "adapter": checkpoint_digest(args.artifact),
                "predictions": outputs,
            }
        ),
        encoding="utf-8",
    )
    print("Held-out endpoint outputs saved locally; inspect protected outputs before producing a release report.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--served-model", required=True)
    parser.add_argument("--base-checkpoint", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--test", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--confirm-authorized", action="store_true")
    asyncio.run(predict(parser.parse_args()))
