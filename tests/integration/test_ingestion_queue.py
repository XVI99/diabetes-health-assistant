import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.knowledge.ingestion import IngestionService
from diabetes_platform.infrastructure.database.ingestion_delivery import (
    LEASE_SECONDS,
    REPUBLISH_SECONDS,
    ingestion_deliveries,
)
from diabetes_platform.infrastructure.database.knowledge import KnowledgeRepository
from diabetes_platform.infrastructure.database.personal import PersonalStore
from diabetes_platform.infrastructure.tasks.celery_app import make_celery


@pytest.fixture
def repository(tmp_path):
    store = PersonalStore(tmp_path / "queue.sqlite")
    owner = store.register("queue-test", "unused-test-hash")["id"]
    repo = KnowledgeRepository(store.engine)
    yield repo, owner
    store.close()


class Publisher:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def publish(self, task_id):
        if self.fail:
            raise ConnectionError("broker disconnected")
        self.sent.append(task_id)

    def close(self):
        pass


class Vectors:
    def __init__(self):
        self.deleted = []

    async def delete_version(self, version):
        self.deleted.append(version)


def service(repo, publisher):
    return IngestionService(
        repo,
        None,
        None,
        Vectors(),
        None,
        LookupError,
        settings=SimpleNamespace(ingestion_backend="celery"),
        publisher=publisher,
    )


def test_outbox_survives_publish_failure_and_dispatches_after_restart(repository):
    repo, owner = repository
    task = repo.create_task(owner, {"version_id": "fixed-version"})
    broken = service(repo, Publisher(fail=True))
    asyncio.run(broken.dispatch_one(task))
    assert repo.task(task)["status"] == "queued"
    assert (
        task not in repo.delivery_candidates()
    )  # ambiguous delivery is not immediately repeated
    from sqlalchemy import update

    with repo.engine.begin() as connection:
        connection.execute(update(ingestion_deliveries).values(dispatch_after=0))
    publisher = Publisher()
    restarted = service(repo, publisher)
    asyncio.run(restarted.dispatch_once())
    assert publisher.sent == [task]


def test_concurrent_delivery_has_one_owner_and_completed_replay_is_ignored(repository):
    repo, owner = repository
    task = repo.create_task(owner, {})
    with ThreadPoolExecutor(max_workers=4) as pool:
        tokens = list(pool.map(lambda _: repo.acquire_delivery(task), range(4)))
    assert sum(token is not None for token in tokens) == 1
    assert repo.task(task)["status"] == "running"
    repo.finish_running(task, status="completed")
    repo.release_delivery(task, next(token for token in tokens if token))
    assert repo.acquire_delivery(task) is None


def test_active_worker_is_not_interrupted_by_api_start_and_expiry_requires_confirmation(
    repository,
):
    repo, owner = repository
    task = repo.create_task(owner, {})
    token = repo.acquire_delivery(task, now=100)
    repo.initialize_outbox()
    assert repo.recover_expired_deliveries(now=101) == 0
    assert repo.task(task)["status"] == "running"
    assert repo.recover_expired_deliveries(now=101 + LEASE_SECONDS) == 1
    assert repo.task(task)["status"] == "interrupted"
    assert task not in repo.delivery_candidates(now=9999)
    repo.claim_resume(task, None)
    assert repo.acquire_delivery(task, now=9999) not in {None, token}


def test_unknown_remote_submission_cannot_be_resumed_automatically(repository):
    repo, owner = repository
    task = repo.create_task(owner, {})
    repo.update_task(
        task, status="waiting_remote", remote={"submission_state": "unknown"}
    )
    with pytest.raises(AppError, match="核对"):
        asyncio.run(service(repo, Publisher()).resume(task))
    assert repo.delivery_candidates() == []


def test_resume_cannot_race_a_worker_that_is_still_releasing_its_lease(repository):
    repo, owner = repository
    task = repo.create_task(owner, {})
    token = repo.acquire_delivery(task)
    repo.update_task(task, status="waiting_remote")
    with pytest.raises(AppError):
        repo.claim_resume(task, None)
    repo.release_delivery(task, token)
    repo.claim_resume(task, None)
    assert task in repo.delivery_candidates()


def test_worker_execution_replay_does_not_repeat_import_and_canceled_tasks_stay_canceled(
    repository,
):
    repo, owner = repository
    task = repo.create_task(owner, {"version_id": "stable-version"})
    importer = service(repo, Publisher())
    calls = []

    async def graph(state):
        calls.append(state["version_id"])

    importer.workflow.graph = SimpleNamespace(ainvoke=graph)

    async def run():
        token = repo.acquire_delivery(task)
        await importer.execute(task, claimed=True)
        repo.release_delivery(task, token)
        await importer.execute(task)

    asyncio.run(run())
    assert calls == ["stable-version"] and repo.task(task)["status"] == "completed"
    canceled = repo.create_task(owner, {})
    repo.cancel_task(canceled)
    assert repo.acquire_delivery(canceled) is None


def test_cross_process_cancellation_stops_work_and_cleans_late_index(repository):
    repo, owner = repository
    task = repo.create_task(owner, {"version_id": "draft-version"})
    importer = service(repo, Publisher())
    entered = asyncio.Event()

    async def graph(state):
        entered.set()
        await asyncio.sleep(20)

    importer.workflow.graph = SimpleNamespace(ainvoke=graph)

    async def run():
        token = repo.acquire_delivery(task)
        execution = asyncio.create_task(importer.execute(task, claimed=True))
        await entered.wait()
        repo.cancel_task(task)  # simulates cancellation from another HTTP process
        await asyncio.wait_for(execution, timeout=3)
        repo.release_delivery(task, token)

    asyncio.run(run())
    assert repo.task(task)["status"] == "canceled"
    assert "draft-version" in importer.vectors.deleted


def test_celery_uses_late_ack_bounded_execution_json_and_no_result_payload():
    app = make_celery(
        SimpleNamespace(
            ingestion_broker_url="memory://", ingestion_queue="test.ingestion"
        )
    )
    try:
        assert app.conf.task_acks_late and app.conf.task_reject_on_worker_lost
        assert app.conf.worker_prefetch_multiplier == 1
        assert app.conf.task_soft_time_limit < app.conf.task_time_limit < LEASE_SECONDS
        assert app.conf.broker_transport_options["visibility_timeout"] > LEASE_SECONDS
        assert app.conf.task_ignore_result and app.conf.task_serializer == "json"
        assert app.conf.task_publish_retry is False and REPUBLISH_SECONDS > 0
    finally:
        app.close()


def test_independent_runner_executes_real_import_and_keeps_draft_unpublished(
    repository,
):
    from pathlib import Path

    from diabetes_platform.core.config import Settings
    from diabetes_platform.infrastructure.documents.blobs import BlobStore
    from diabetes_platform.infrastructure.tasks.runner import process_document

    repo, owner = repository
    settings = Settings(mode="demo")
    settings.personal_db = Path(repo.engine.url.database)
    settings.ingestion_backend = "celery"
    publisher = Publisher()
    submitter = IngestionService(
        repo,
        None,
        BlobStore(settings),
        None,
        None,
        LookupError,
        settings=settings,
        publisher=publisher,
    )

    async def run():
        result = await submitter.submit(
            owner,
            "独立Worker合成资料",
            "guide.md",
            ("# 健康资料\n\n此为合成工程测试资料，不能用于医学决策。" * 12).encode(),
            "https://example.test/guide",
            "structured",
            source_org="合成测试机构",
        )
        await process_document(result["id"], settings)
        await process_document(result["id"], settings)  # broker replay after commit
        return result["id"]

    task_id = asyncio.run(run())
    task = repo.task(task_id)
    assert task["status"] == "completed", task["error"]
    version = repo.version(task["version_id"])
    assert version["status"] == "draft" and version["chunks"]
    assert repo.active_chunks() == []
    assert all(node["attempt"] == 1 for node in task["nodes"])
