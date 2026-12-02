"""One process logger with context identity; never log bodies, SQL parameters or DSNs."""

import logging
import sys
from pathlib import Path

from loguru import logger

from diabetes_platform.core.request_context import request_id, run_id

_sinks = {}


def inject_context(record):
    record["extra"]["request_id"] = request_id.get()
    record["extra"]["run_id"] = run_id.get()


logger.configure(patcher=inject_context)


class ContextLogHandler(logging.Handler):
    def emit(self, record):
        # Only our own deliberately bounded messages enter this sink. Provider,
        # HTTP client and SQLAlchemy exceptions may contain credentials or inputs.
        logger.opt(depth=1).log(record.levelname, record.getMessage())


def configure_logging(settings):
    path = Path(settings.log_dir).resolve()
    if path in _sinks:
        return
    # Reconfiguring an isolated TestClient/app must not keep writing into every
    # previously opened application's file. The service uses one worker process.
    for sink in _sinks.values():
        logger.remove(sink)
    previously_configured = bool(_sinks)
    _sinks.clear()
    path.mkdir(parents=True, exist_ok=True)
    if not previously_configured:
        logger.remove()
        logger.add(
            sys.stderr,
            level=settings.log_level,
            format="{time:HH:mm:ss} | {level} | request={extra[request_id]} run={extra[run_id]} | {message}",
            diagnose=False,
            backtrace=False,
        )
        for name in ("diabetes_requests", "diabetes_platform"):
            target = logging.getLogger(name)
            target.handlers = [ContextLogHandler()]
            target.setLevel(settings.log_level)
            target.propagate = False
    _sinks[path] = logger.add(
        path / "application.jsonl",
        level=settings.log_level,
        serialize=True,
        rotation=settings.log_rotation,
        retention=settings.log_retention,
        encoding="utf-8",
        diagnose=False,
        backtrace=False,
    )
