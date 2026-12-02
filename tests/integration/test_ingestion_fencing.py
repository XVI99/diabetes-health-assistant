"""Stale delivery tokens cannot commit tasks, node records or draft snapshots."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from diabetes_platform.domain.knowledge.ingestion import IngestionService
from diabetes_platform.infrastructure.database.ingestion_delivery import (
    DeliveryLeaseLost,
    ingestion_deliveries,
)
from diabetes_platform.infrastructure.database.knowledge import KnowledgeRepository
from diabetes_platform.infrastructure.database.personal import PersonalStore


@pytest.fixture
def delivery(tmp_path):
    store = PersonalStore(tmp_path / "fencing.sqlite")
    controller = KnowledgeRepository(store.engine)
    owner = store.register("synthetic-fencing-owner", "fixture-only")["id"]
    version_id = str(uuid4())
    task_id = controller.create_task(owner, {"version_id": version_id})
    token = controller.acquire_delivery(task_id)
    old = KnowledgeRepository(store.engine)
    old.bind_delivery(task_id, token)
    yield store, controller, old, task_id, version_id, token
    store.close()


def takeover(store, controller, task_id):
    with store.engine.begin() as connection:
        connection.execute(update(ingestion_deliveries).where(
            ingestion_deliveries.c.task_id == task_id,
        ).values(lease_until=time.time() - 1))
    assert controller.recover_expired_deliveries() == 1
    controller.claim_resume(task_id, None)
    token = controller.acquire_delivery(task_id)
    new = KnowledgeRepository(store.engine)
    new.bind_delivery(task_id, token)
    return new, token


def persist(repo, version_id, task_id, text):
    return repo.create_version(
        "合成fencing资料", "https://example.test/fencing", "review_required_upload",
        "fixed-source-digest", [{"page": 1, "text": text}],
        [{"id": "fixture-chunk", "version": version_id, "text": text}], [], version_id,
        report={"task_id": task_id, "quality": {"blockers": [], "warnings": []}},
    )


def test_stale_owner_cannot_overwrite_successor_task_nodes_or_draft(delivery):
    store, controller, old, task_id, version_id, old_token = delivery
    node_id = old.node_start(task_id, "parse", "解析")
    persist(old, version_id, task_id, "old snapshot")
    new, new_token = takeover(store, controller, task_id)
    persist(new, version_id, task_id, "successor snapshot")
    for attempt in (
        lambda: old.finish_running(task_id, status="completed"),
        lambda: old.update_task(task_id, status="failed", error="stale"),
        lambda: old.node_start(task_id, "persist", "旧保存"),
        lambda: old.node_finish(node_id, "completed"),
        lambda: old.save_report(version_id, {"task_id": task_id, "stale": True}),
        lambda: persist(old, version_id, task_id, "stale overwrite"),
        lambda: old.publish(version_id, "worker-cannot-review"),
    ):
        with pytest.raises(DeliveryLeaseLost):
            attempt()
    old.release_delivery(task_id, old_token)
    with store.engine.connect() as connection:
        assert connection.scalar(select(ingestion_deliveries.c.token).where(
            ingestion_deliveries.c.task_id == task_id,
        )) == new_token
    assert controller.task(task_id)["status"] == "running"
    assert controller.version(version_id)["pages"][0]["text"] == "successor snapshot"
    assert controller.node_history(task_id)[0]["status"] == "interrupted"
    assert controller.active_chunks() == []
    assert new.finish_running(task_id, status="completed", version_id=version_id)


def test_expired_owner_cannot_commit_or_clear_lease_before_recovery(delivery):
    store, controller, old, task_id, _, token = delivery
    with store.engine.begin() as connection:
        connection.execute(update(ingestion_deliveries).where(
            ingestion_deliveries.c.task_id == task_id,
        ).values(lease_until=time.time() - 1))
    with pytest.raises(DeliveryLeaseLost):
        old.update_task(task_id, status="completed")
    old.release_delivery(task_id, token)
    assert controller.recover_expired_deliveries() == 1
    assert controller.task(task_id)["status"] == "interrupted"


def test_bound_delivery_cannot_mutate_another_task_or_version(delivery):
    _, controller, old, _, _, _ = delivery
    with pytest.raises(DeliveryLeaseLost):
        old.update_task(str(uuid4()), error="foreign task")
    with pytest.raises(DeliveryLeaseLost):
        old.create_version("foreign", "", "upload", "sha", [], [], [], str(uuid4()))
    with pytest.raises(DeliveryLeaseLost):
        old.create_task("foreign", {})
    assert controller.active_chunks() == []


def test_lease_expiring_while_waiting_for_sqlite_writer_lock_is_rejected(delivery):
    store, controller, old, task_id, _, _ = delivery
    expires = time.time() + 0.35
    with store.engine.begin() as connection:
        connection.execute(update(ingestion_deliveries).where(
            ingestion_deliveries.c.task_id == task_id,
        ).values(lease_until=expires))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.engine.begin() as blocker:
            blocker.execute(update(ingestion_deliveries).where(
                ingestion_deliveries.c.task_id == task_id,
            ).values(attempts=1))
            future = pool.submit(old.update_task, task_id, error="must-not-commit")
            while time.time() < expires + 0.1:
                time.sleep(0.01)
        with pytest.raises(DeliveryLeaseLost):
            future.result(timeout=5)
    assert controller.task(task_id)["error"] != "must-not-commit"


def test_ownership_lost_during_external_write_does_not_cleanup_successor_index(delivery):
    store, controller, old, task_id, version_id, _ = delivery
    calls = []

    class Vectors:
        async def delete_version(self, version):
            calls.append(("delete", version))

        async def write(self, chunks, prepared):
            calls.append(("write", len(chunks)))
            takeover(store, controller, task_id)
            return {"mode": "lexical", "lexical_chunks": len(chunks)}

    importer = IngestionService(
        old, None, None, Vectors(), None, LookupError, worker_mode=True,
        settings=SimpleNamespace(ingestion_backend="celery"),
    )

    async def graph(state):
        await importer.workflow.index({
            "version_id": version_id, "chunks": [{"id": "fixture"}], "prepared": [],
        })

    importer.workflow.graph = SimpleNamespace(ainvoke=graph)
    asyncio.run(importer.execute(task_id, claimed=True))
    # The initial delete was owned. No stale cleanup follows the in-flight write.
    assert calls == [("delete", version_id), ("write", 1)]
    assert controller.task(task_id)["status"] == "running"
    assert controller.active_chunks() == []


def test_stale_index_call_is_rejected_before_external_io(delivery):
    store, controller, old, task_id, version_id, _ = delivery
    takeover(store, controller, task_id)
    calls = []

    class Vectors:
        async def delete_version(self, version):
            calls.append(version)

    importer = IngestionService(
        old, None, None, Vectors(), None, LookupError, worker_mode=True,
        settings=SimpleNamespace(ingestion_backend="celery"),
    )
    with pytest.raises(DeliveryLeaseLost):
        asyncio.run(importer.workflow.index({"version_id": version_id}))
    assert calls == []
