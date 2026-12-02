"""Linux worker: celery -A diabetes_platform.infrastructure.tasks.worker:app worker --pool=prefork -c 2

Importing this entrypoint deliberately loads deployment settings. Do not import it
from HTTP routes. Each job owns its event loop and closes its network clients.
"""

import asyncio
import sys
from uuid import UUID

from celery.signals import worker_process_init, worker_process_shutdown

from diabetes_platform.core.config import Settings
from diabetes_platform.infrastructure.observability import Observability
from diabetes_platform.infrastructure.tasks.celery_app import make_celery
from diabetes_platform.infrastructure.tasks.runner import process_document

settings = Settings()
if settings.ingestion_backend != "celery":
    raise RuntimeError("独立Worker需要INGESTION_BACKEND=celery")
if sys.platform == "win32":
    raise RuntimeError("Celery Worker请在Linux容器或WSL运行；执行租约依赖prefork硬超时")

app = make_celery(settings)
observer = None


@worker_process_init.connect
def start_observer(**kwargs):
    global observer
    # Create threads/exporters after fork; reuse for every job in this child.
    observer = Observability(settings)


@worker_process_shutdown.connect
def close_observer(**kwargs):
    if observer is not None:
        observer.close()


@app.task(name="diabetes.ingest_document", bind=True, max_retries=3)
def ingest_document(self, task_id):
    if not isinstance(task_id, str):
        return
    try:
        UUID(task_id)
    except ValueError:
        return
    try:
        asyncio.run(process_document(task_id, settings, observer=observer))
    except Exception:  # noqa: BLE001 - Broker retry uses only a sanitized exception.
        # No raw document/provider/credential-bearing exception reaches Celery logs.
        # The DB claim makes repeated delivery harmless; interrupted tasks require
        # explicit confirmation, so this retry cannot blindly repeat remote work.
        if self.request.retries >= self.max_retries:
            raise RuntimeError("document_worker_unavailable") from None
        retry = self.retry(
            exc=RuntimeError("document_worker_unavailable"), countdown=15, throw=False
        )
        raise retry from None
