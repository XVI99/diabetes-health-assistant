# 第3阶段实现；对应讲解见 doc/03 阶段教程。
"""Publication, ownership and task states through the application."""

import asyncio
import io
import zipfile
from uuid import uuid4

import httpx
import pytest
from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.knowledge_tables import (
    answer_feedback,
    answer_traces,
)
from diabetes_platform.infrastructure.database.models import users
from diabetes_platform.infrastructure.retrieval.managed import VectorIndex
from fastapi.testclient import TestClient
from scripts.evaluate_retrieval import retrieval_scores
from sqlalchemy import select, update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.domain.knowledge.chunking import chunk_pages, windows
from diabetes_platform.domain.knowledge.service import reciprocal_rank_fusion
from diabetes_platform.infrastructure.documents.mineru import MinerUClient

WRITE = {"X-Requested-With": "diabetes-ui"}
REVIEW = {
    "source_checked": True,
    "content_checked": True,
    "assets_checked": True,
    "retrieval_checked": True,
    "warnings_acknowledged": True,
    "note": "合成测试：已核对来源和切片",
}


def login(client, username="reviewer", role="admin"):
    body = {"username": username, "password": "only-for-tests-123"}
    assert (
        client.post("/api/auth/register", json=body, headers=WRITE).status_code == 201
    )
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(
            update(users).where(users.c.username == username).values(role=role)
        )
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    assert response.status_code == 200
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def upload(client, headers, text, title="受控知识测试"):
    response = client.post(
        "/api/knowledge/admin/import",
        data={"title": title, "category": "screening"},
        files={"file": ("guide.md", text.encode("utf-8"))},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    task_id = response.json()["id"]
    client.portal.call(client.app.state.services.ingestion.queue.join)
    task = client.get("/api/knowledge/admin/tasks/" + task_id).json()
    assert task["status"] == "completed", task
    return task["version_id"]


def test_review_replacement_and_retirement():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        version = upload(
            client, headers, "知识标记甲ABC：人工合成的测试资料，不是医学依据。"
        )
        assert (
            client.post("/api/qa", json={"question": "知识标记甲ABC"}).json()["status"]
            == "insufficient_evidence"
        )
        assert (
            client.post(
                f"/api/knowledge/admin/versions/{version}/publish",
                json=REVIEW,
                headers=headers,
            ).status_code
            == 200
        )
        answer = client.post("/api/qa", json={"question": "知识标记甲ABC"}).json()
        assert any(item["version"] == version for item in answer["evidence"])
        second = upload(client, headers, "知识标记乙DEF：新版合成测试资料。")
        assert (
            client.post(
                f"/api/knowledge/admin/versions/{second}/publish",
                json=REVIEW,
                headers=headers,
            ).status_code
            == 200
        )
        assert all(
            item["version"] != version
            for item in client.app.state.services.knowledge_repo.active_chunks()
        )
        assert (
            client.get(f"/api/knowledge/versions/{second}").json()["category"]
            == "screening"
        )
        client.cookies.clear()
        assert client.get(f"/api/knowledge/versions/{version}").status_code == 404
        assert client.get("/api/knowledge/admin/versions").status_code == 401


def test_assets_feedback_ownership_and_delete_cascade():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client)
        version = upload(
            client, headers, "测试表格\n|项目|说明|\n|---|---|\n|甲|仅用于测试|"
        )
        data = client.get(f"/api/knowledge/versions/{version}").json()
        key = data["assets"][0]["key"]
        assert (
            client.get(f"/api/knowledge/versions/{version}/assets/{key}").status_code
            == 200
        )
        cookie = client.cookies["diabetes_learn_session"]
        client.cookies.clear()
        ordinary = login(client, "ordinary", "user")
        assert client.get("/api/knowledge/admin/versions").status_code == 403
        assert (
            client.get(f"/api/knowledge/versions/{version}/assets/{key}").status_code
            == 404
        )
        conversation = client.post(
            "/api/me/conversations", json={}, headers=ordinary
        ).json()["id"]
        result = client.post(
            f"/api/me/conversations/{conversation}/messages",
            json={"question": "BMI怎么填写"},
            headers=ordinary,
        ).json()
        trace_id = result["trace_id"]
        body = {"trace_id": trace_id, "category": "unclear", "comment": "测试反馈"}
        assert (
            client.post(
                "/api/knowledge/feedback", json=body, headers=ordinary
            ).status_code
            == 201
        )
        ordinary_cookie = client.cookies["diabetes_learn_session"]
        client.cookies.clear()
        client.cookies.set("diabetes_learn_session", cookie)
        assert (
            client.post(
                "/api/knowledge/feedback", json=body, headers=headers
            ).status_code
            == 404
        )
        client.cookies.clear()
        client.cookies.set("diabetes_learn_session", ordinary_cookie)
        assert (
            client.delete(
                f"/api/me/conversations/{conversation}", headers=ordinary
            ).status_code
            == 200
        )
        with client.app.state.services.store.engine.connect() as connection:
            assert not connection.execute(select(answer_traces)).all()
            assert not connection.execute(select(answer_feedback)).all()


def test_unknown_remote_submission_and_resume_cas():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        login(client)
        services = client.app.state.services
        owner = client.get("/api/auth/me").json()["id"]
        task_id = services.knowledge_repo.create_task(owner, {})
        services.knowledge_repo.update_task(
            task_id, status="interrupted", remote={"submission_state": "unknown"}
        )
        with pytest.raises(AppError, match="核对"):
            client.portal.call(services.ingestion.resume, task_id)
        with pytest.raises(AppError, match="跨来源"):
            client.portal.call(
                services.ingestion.resume,
                task_id,
                {
                    "status_url": "https://other.example/task",
                    "result_url": "https://other.example/result",
                },
            )
        services.knowledge_repo.claim_resume(task_id, None)
        with pytest.raises(AppError, match="状态"):
            services.knowledge_repo.claim_resume(task_id, None)


def test_chunking_fusion_and_metrics():
    assert windows("abcdefghij", 6, 2) == ["abcdef", "efghij"]
    with pytest.raises(ValueError):
        windows("text", 5, 5)
    chunks = asyncio.run(
        chunk_pages(
            [{"page": 1, "text": "a" * 900}],
            str(uuid4()),
            "title",
            "https://example.org",
        )
    )
    assert chunks[1]["text"] in chunks[1]["parent_text"]
    allowed = {"a": {"id": "a"}, "b": {"id": "b"}}
    fused = reciprocal_rank_fusion(
        [[{"id": "old"}, {"id": "a"}, {"id": "a"}], [{"id": "b"}, {"id": "a"}]], allowed
    )
    assert [row["id"] for row in fused] == ["a", "b"]
    assert fused[0]["rrf_score"] == pytest.approx(2 / 62)
    assert retrieval_scores("x", [{"url": "z"}, {"url": "x"}])["reciprocal_rank"] == 0.5


def test_real_qdrant_protocol_with_controlled_vectors():
    class ControlledEmbeddings:
        enabled = True
        identity = "controlled_vectors_not_semantic_model"

        async def embed(self, texts):
            return [[1.0, 0.0] if "alpha" in text else [0.0, 1.0] for text in texts]

    async def run():
        index = VectorIndex(Settings(mode="demo"), ControlledEmbeddings())
        a, b = str(uuid4()), str(uuid4())
        try:
            await index.index(
                [
                    {"id": a, "text": "alpha", "version": "v1"},
                    {"id": b, "text": "beta", "version": "v2"},
                ]
            )
            assert (await index.search("alpha"))[0]["id"] == a
        finally:
            await index.close()

    asyncio.run(run())


def test_mineru_v1_artifacts_and_resume_without_resubmit():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("images/diagram.png", b"controlled-image-bytes")
    seen, handles = [], []

    def handler(request):
        seen.append((request.method, request.url.path))
        if request.url.path == "/v1/tasks":
            assert request.url.params.get_list("output_formats") == ["markdown", "middle_json", "zip"]
            return httpx.Response(
                202,
                json={
                    "status_url": "/v1/tasks/t1",
                    "result_url": "/v1/tasks/t1/result",
                },
            )
        if request.url.path == "/v1/tasks/t1":
            return httpx.Response(200, json={"status": "completed"})
        if request.url.path.endswith("/result"):
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "status": "completed",
                            "output_files": {
                                "markdown": {"file_id": "md1"},
                                "zip": {"file_id": "zip1"},
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/v1/files/md1/content":
            return httpx.Response(200, text="|项目|内容|\n|---|---|\n|测试|受控响应|")
        if request.url.path == "/v1/files/zip1/content":
            return httpx.Response(200, content=archive.getvalue())
        return httpx.Response(404)

    async def remember(value):
        handles.append(value)

    async def run():
        adapter = MinerUClient(
            "http://mineru.local", transport=httpx.MockTransport(handler)
        )
        pages, images = await adapter.parse("scan.pdf", b"test", on_remote=remember)
        assert pages[0]["page"] is None and "|项目|" in pages[0]["text"]
        assert images[0]["name"] == "diagram.png"
        await adapter.parse("scan.pdf", b"test", remote=handles[-1])

    asyncio.run(run())
    assert handles[0] == {"submission_state": "unknown"}
    assert sum(method == "POST" for method, _ in seen) == 1


def test_retrieval_rechecks_publication_after_remote_calls():
    from types import SimpleNamespace

    from diabetes_platform.domain.knowledge.service import ReviewedKnowledge

    chunk = {
        "id": "test-id",
        "version": "v1",
        "text": "evidence",
        "parent_text": "parent evidence",
        "strategy": "small_to_big",
    }

    class Repository:
        calls = 0

        def active_chunks(self):
            self.calls += 1
            return [chunk] if self.calls == 1 else []

    class Vectors:
        async def search(self, text, allowed_versions=None):
            assert allowed_versions == {"v1"}
            return [{"id": "test-id"}, {"id": "retired-id"}]

    class Reranker:
        async def rank(self, question, candidates):
            assert [item["id"] for item in candidates] == ["test-id"]
            return candidates

    service = ReviewedKnowledge(
        Repository(),
        Vectors(),
        Reranker(),
        None,
        SimpleNamespace(hyde_enabled=False),
        lambda chunks, question: [],
    )
    assert asyncio.run(service.retrieve("question")) == []


def test_retrieval_failure_preserves_classifier_result():
    class BrokenKnowledge:
        async def retrieve(self, question):
            raise AppError("受控索引故障", 503)

    with TestClient(create_app(Settings(mode="demo"))) as client:
        import json

        from diabetes_platform.core.config import ROOT

        client.app.state.services.health.knowledge = BrokenKnowledge()
        body = json.loads(
            (ROOT / "examples/assessment.json").read_text(encoding="utf-8")
        )
        result = client.post("/api/assessment", json=body)
        assert result.status_code == 200
        assert result.json()["advice"]["status"] == "unavailable"
        assert 0 <= result.json()["prediction"]["score"] <= 1
