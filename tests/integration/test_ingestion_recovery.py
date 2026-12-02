"""Recover interrupted imports and report actual preview capabilities.

All files, model outputs and remote handles are synthetic. No external service
is contacted: the real application, SQLite journal and local Qdrant are used.
"""

import asyncio
from copy import deepcopy
from pathlib import Path
from threading import Event
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.infrastructure.database.models import users
from diabetes_platform.infrastructure.documents.mineru import MinerUClient

WRITE = {"X-Requested-With": "diabetes-ui"}


def reviewer_session(client):
    credentials = {
        "username": "recovery_reviewer",
        "password": "synthetic-test-password-123",
    }
    assert (
        client.post("/api/auth/register", json=credentials, headers=WRITE).status_code
        == 201
    )
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(
            update(users)
            .where(users.c.username == credentials["username"])
            .values(role="admin")
        )
    response = client.post("/api/auth/login", json=credentials, headers=WRITE)
    assert response.status_code == 200
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def submit(
    client,
    headers,
    filename="synthetic.md",
    text="# 软件测试\n合成恢复测试资料标记。",
    wait=True,
):
    response = client.post(
        "/api/knowledge/admin/import",
        data={
            "title": "恢复与预览合成资料",
            "strategy": "structured",
            "source_org": "软件测试",
            "issued_at": "2026-10-22",
            "audience": "软件学习者",
        },
        files={"file": (filename, text.encode("utf-8"))},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    task_id = response.json()["id"]
    if wait:
        client.portal.call(client.app.state.services.ingestion.queue.join)
    return task_id, client.get(f"/api/knowledge/admin/tasks/{task_id}").json()


def artifact_json(client, task, node_name):
    attempts = [node for node in task["nodes"] if node["node"] == node_name]
    latest = max(attempts, key=lambda node: node["attempt"])
    assert latest["status"] == "completed"
    response = client.get(latest["artifacts"][0]["url"])
    assert response.status_code == 200
    return response.json()


def test_resume_replaces_the_whole_persisted_draft_after_interruption(monkeypatch):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = reviewer_session(client)
        services = client.app.state.services
        fixture = (
            Path(__file__).resolve().parents[2]
            / "examples/knowledge_import/mixed-guide.zip"
        )
        with ZipFile(fixture) as archive:
            image = archive.read("images/diagram.png")
        generation = 0

        async def changing_parser(
            filename, content, remote=None, on_remote=None, parser_mode="structured"
        ):
            nonlocal generation
            generation += 1
            title = "饮食管理" if generation == 1 else "活动管理"
            marker = "旧解析文本甲" if generation == 1 else "新解析文本乙"
            return [
                {
                    "page": None,
                    "text": f"# {title}\n{marker}，仅为软件测试。\n\n![流程图](images/diagram.png)",
                    "parser": "controlled_parser",
                }
            ], [
                {
                    "page": None,
                    "name": "diagram.png",
                    "path": "images/diagram.png",
                    "content": image,
                }
            ]

        monkeypatch.setattr(
            services.ingestion.workflow.parser, "parse", changing_parser
        )
        original_persist = services.ingestion.workflow.persist
        interrupted_versions = []
        persisted = Event()

        async def persist_then_interrupt(state):
            output = await original_persist(state)
            if not interrupted_versions:
                interrupted_versions.append(
                    services.knowledge_repo.version(state["version_id"])
                )
                persisted.set()
                # Remain at the crash window until the test actually stops the
                # worker, rather than merely raising inside a LangGraph child.
                await asyncio.Event().wait()
            return output

        monkeypatch.setattr(
            services.ingestion.workflow, "persist", persist_then_interrupt
        )
        task_id, _ = submit(client, headers, wait=False)
        assert persisted.wait(timeout=10), "persist did not commit the first draft"
        client.portal.call(services.ingestion.close)
        client.portal.call(services.ingestion.queue.join)
        task = client.get(f"/api/knowledge/admin/tasks/{task_id}").json()
        assert task["status"] == "interrupted", (
            task["error"],
            [(node["node"], node["status"], node["error"]) for node in task["nodes"]],
        )
        old_version = interrupted_versions[0]
        assert old_version["status"] == "draft"
        assert "旧解析文本甲" in old_version["pages"][0]["text"]

        client.portal.call(services.ingestion.start)
        response = client.post(
            f"/api/knowledge/admin/tasks/{task_id}/resume", headers=headers
        )
        assert response.status_code == 200, response.text
        client.portal.call(services.ingestion.queue.join)
        completed = client.get(f"/api/knowledge/admin/tasks/{task_id}").json()
        assert completed["status"] == "completed", completed
        assert completed["version_id"] == old_version["id"]
        current = services.knowledge_repo.version(completed["version_id"])
        assert generation == 2
        assert current["status"] == "draft"
        assert current["sha256"] == old_version["sha256"]
        assert "新解析文本乙" in current["pages"][0]["text"]
        assert all("旧解析文本甲" not in chunk["text"] for chunk in current["chunks"])
        assert (
            current["import_report"]["topics"]["topics"]
            != old_version["import_report"]["topics"]["topics"]
        )
        old_image = next(
            asset for asset in old_version["assets"] if asset["kind"] == "image"
        )
        new_image = next(
            asset for asset in current["assets"] if asset["kind"] == "image"
        )
        assert new_image["key"] != old_image["key"]
        assert any(
            new_image["key"] in chunk["asset_ids"] for chunk in current["chunks"]
        )
        assert all(
            old_image["key"] not in chunk["asset_ids"] for chunk in current["chunks"]
        )
        assert artifact_json(client, completed, "images")["assets"] == current["assets"]
        assert artifact_json(client, completed, "images")["pages"] == current["pages"]
        assert artifact_json(client, completed, "topics")["chunks"] == current["chunks"]
        assert (
            artifact_json(client, completed, "quality")
            == current["import_report"]["quality"]
        )
        assert (
            len([node for node in completed["nodes"] if node["node"] == "persist"]) == 2
        )


def test_unknown_remote_timeout_can_be_recovered_only_with_a_verified_handle(
    monkeypatch,
):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = reviewer_session(client)
        services = client.app.state.services
        submissions = 0
        parses = 0

        class TimeoutOnceParser:
            mineru = MinerUClient("https://synthetic-mineru.example")

            async def parse(
                self,
                filename,
                content,
                remote=None,
                on_remote=None,
                parser_mode="structured",
            ):
                nonlocal submissions, parses
                parses += 1
                if remote is None:
                    submissions += 1
                    await on_remote({"submission_state": "unknown"})
                    raise httpx.ReadTimeout(
                        "synthetic lost response",
                        request=httpx.Request(
                            "POST", self.mineru.base_url + "/v1/tasks"
                        ),
                    )
                assert remote == {
                    "status_url": self.mineru.base_url + "/v1/tasks/known-task",
                    "result_url": self.mineru.base_url + "/v1/tasks/known-task/result",
                }
                return [
                    {
                        "page": None,
                        "text": "# 软件测试\n合成远端恢复后的完整正文。",
                        "parser": "controlled_remote",
                    }
                ], []

        adapter = TimeoutOnceParser()
        monkeypatch.setattr(services.ingestion, "parser", adapter)
        monkeypatch.setattr(services.ingestion.workflow, "parser", adapter)
        task_id, task = submit(
            client, headers, filename="synthetic.pdf", text="%PDF-synthetic"
        )
        assert task["status"] == "waiting_remote", task
        assert task["remote"] == {"submission_state": "unknown"}
        assert (
            client.post(
                f"/api/knowledge/admin/tasks/{task_id}/resume", headers=headers
            ).status_code
            == 409
        )
        rejected = client.post(
            f"/api/knowledge/admin/tasks/{task_id}/resume",
            json={
                "status_url": "https://other.example/task",
                "result_url": "https://other.example/result",
            },
            headers=headers,
        )
        assert rejected.status_code == 502
        assert services.knowledge_repo.task(task_id)["status"] == "waiting_remote"
        response = client.post(
            f"/api/knowledge/admin/tasks/{task_id}/resume",
            json={
                "status_url": "/v1/tasks/known-task",
                "result_url": "/v1/tasks/known-task/result",
            },
            headers=headers,
        )
        assert response.status_code == 200, response.text
        client.portal.call(services.ingestion.queue.join)
        completed = services.knowledge_repo.task(task_id)
        assert completed["status"] == "completed", completed
        assert completed["remote"] is None
        assert submissions == 1
        assert parses == 2


@pytest.mark.parametrize(
    "enabled", [False, True], ids=["embedding_disabled", "embedding_identity_changed"]
)
def test_preview_reports_lexical_when_historical_dense_index_is_unusable(
    monkeypatch, enabled
):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = reviewer_session(client)
        _, task = submit(client, headers)
        assert task["status"] == "completed", task
        services = client.app.state.services
        report = deepcopy(services.knowledge_repo.import_report(task["version_id"]))
        report["index"].update(mode="dense", model="historical-dense-model")
        services.knowledge_repo.save_report(task["version_id"], report)
        monkeypatch.setattr(services.embedder, "enabled", enabled)
        monkeypatch.setattr(services.embedder, "identity", "different-current-model")

        async def wrong_model_must_not_be_called(*args, **kwargs):
            raise AssertionError(
                "Preview must not use a disabled or mismatched dense model"
            )

        monkeypatch.setattr(services.vectors, "search", wrong_model_must_not_be_called)
        monkeypatch.setattr(services.vectors, "index", wrong_model_must_not_be_called)
        response = client.post(
            f"/api/knowledge/admin/versions/{task['version_id']}/preview",
            json={"question": "合成恢复测试资料标记"},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["mode"] == "lexical"
        assert "词法" in result["notice"]
        assert any(
            reason in result["notice"] for reason in ("未配置", "不一致", "不可用")
        )
        assert result["items"]
        assert all(chunk["version"] == task["version_id"] for chunk in result["items"])


def test_preview_rebuilds_a_same_model_draft_after_local_vector_restart(monkeypatch):
    class ControlledEmbedding:
        enabled = True
        identity = "controlled-preview-recovery-not-a-semantic-model"
        calls = 0

        async def embed(self, texts):
            self.calls += 1
            return [[1.0, 0.5] for _ in texts]

    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = reviewer_session(client)
        services = client.app.state.services
        embedder = ControlledEmbedding()
        monkeypatch.setattr(services, "embedder", embedder)
        monkeypatch.setattr(services.ingestion, "embedder", embedder)
        monkeypatch.setattr(services.ingestion.workflow, "embedder", embedder)
        vectors = services.vectors
        monkeypatch.setattr(vectors, "embedder", embedder)
        monkeypatch.setattr(vectors, "collection", "health_" + embedder.identity)
        _, task = submit(client, headers)
        assert task["status"] == "completed", task
        assert (
            services.knowledge_repo.import_report(task["version_id"])["index"]["mode"]
            == "dense"
        )
        before = embedder.calls

        async def restart_local_vectors():
            await vectors.client.close()
            vectors.client = AsyncQdrantClient(location=":memory:")
            vectors.ready = False
            vectors.dimension = 0
            assert not await vectors.client.collection_exists(vectors.collection)

        client.portal.call(restart_local_vectors)
        response = client.post(
            f"/api/knowledge/admin/versions/{task['version_id']}/preview",
            json={"question": "合成恢复测试资料标记"},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["mode"] == "dense"
        assert vectors.ready
        assert embedder.calls > before
        assert result["items"]
        assert all(chunk["version"] == task["version_id"] for chunk in result["items"])

        async def stored_count():
            return (
                await vectors.client.count(
                    vectors.collection,
                    count_filter=models.Filter(
                        must=[
                            models.FieldCondition(
                                key="version",
                                match=models.MatchValue(value=task["version_id"]),
                            )
                        ]
                    ),
                    exact=True,
                )
            ).count

        assert client.portal.call(stored_count) == len(
            services.knowledge_repo.version(task["version_id"])["chunks"]
        )
        assert services.knowledge_repo.version(task["version_id"])["status"] == "draft"
