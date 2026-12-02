"""Concurrent log identities stay separate and file rotation actually happens."""

import asyncio
import json

from loguru import logger

from diabetes_platform.core.config import Settings
from diabetes_platform.core.logging import configure_logging
from diabetes_platform.core.request_context import request_id, run_id


def test_request_identity_survives_await_and_is_reset(tmp_path):
    settings = Settings(mode="demo")
    settings.log_dir = tmp_path / "trace"
    configure_logging(settings)

    async def worker(name):
        token = request_id.set(name)
        run_token = run_id.set("run-" + name)
        try:
            await asyncio.sleep(0)
            logger.info("context_probe")
        finally:
            run_id.reset(run_token)
            request_id.reset(token)

    before = request_id.get()

    async def execute():
        await asyncio.gather(worker("trace-a"), worker("trace-b"))

    asyncio.run(execute())
    assert request_id.get() == before
    records = [
        json.loads(line)["record"]
        for line in (settings.log_dir / "application.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert {(r["extra"]["request_id"], r["extra"]["run_id"]) for r in records} == {
        ("trace-a", "run-trace-a"),
        ("trace-b", "run-trace-b"),
    }


def test_small_log_files_rotate(tmp_path):
    settings = Settings(mode="demo")
    settings.log_dir = tmp_path / "rotation"
    settings.log_rotation = "1 KB"
    configure_logging(settings)
    for index in range(12):
        logger.info("rotation_probe index={}", index)
    assert len(list(settings.log_dir.glob("application*.jsonl"))) > 1
