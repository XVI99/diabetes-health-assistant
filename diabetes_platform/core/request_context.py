"""Request and detached-job identity shared by async tasks and thread adapters."""

from contextvars import ContextVar

request_id: ContextVar[str] = ContextVar("request_id", default="startup")
run_id: ContextVar[str] = ContextVar("run_id", default="-")
