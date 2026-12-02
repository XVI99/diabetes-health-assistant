"""九节点导入、审核与发布边界；使用合成文档及受控本地向量，不调用云服务。"""

import base64
import hashlib
import io
import zipfile
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, inspect, select, update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.infrastructure.database.knowledge_tables import (
    ingestion_tasks,
    knowledge_documents,
    knowledge_versions,
)
from diabetes_platform.infrastructure.database.models import metadata, users
from diabetes_platform.infrastructure.documents.mineru import RemotePending

WRITE = {"X-Requested-With": "diabetes-ui"}
REVIEW = {
    "source_checked": True,
    "content_checked": True,
    "assets_checked": True,
    "retrieval_checked": True,
    "warnings_acknowledged": True,
    "note": "人工合成验收资料：已核对来源标识、正文、图片、试检索和降级警告；不作为医学依据。",
}
EXPECTED_NODES = [
    "validate",
    "parse",
    "images",
    "chunk",
    "topics",
    "embed",
    "index",
    "quality",
    "persist",
]


def sign_in(client, username="pipeline_reviewer", role="admin"):
    credentials = {"username": username, "password": "pipeline-only-tests-123"}
    response = client.post("/api/auth/register", json=credentials, headers=WRITE)
    assert response.status_code == 201, response.text
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(
            update(users).where(users.c.username == username).values(role=role)
        )
    response = client.post("/api/auth/login", json=credentials, headers=WRITE)
    assert response.status_code == 200, response.text
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def import_file(
    client,
    headers,
    content,
    filename="controlled.md",
    title="九节点合成资料",
    **metadata,
):
    if isinstance(content, str):
        content = content.encode("utf-8")
    response = client.post(
        "/api/knowledge/admin/import",
        data={"title": title, "category": "screening", **metadata},
        files={"file": (filename, content)},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    client.portal.call(client.app.state.services.ingestion.queue.join)
    task = client.get("/api/knowledge/admin/tasks/" + response.json()["id"])
    assert task.status_code == 200, task.text
    return task.json()


def completed_version(client, task):
    assert task["status"] == "completed", task
    response = client.get("/api/knowledge/versions/" + task["version_id"])
    assert response.status_code == 200, response.text
    return response.json()


def test_nine_nodes_artifact_hashes_metadata_draft_isolation_and_review_gate():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        task = import_file(
            client,
            headers,
            "# 合成筛查手册\n## 合成记录甲\n管道标记ALPHA：问卷与随访流程的合成验收文字。",
            source_url="https://example.org/synthetic-manual",
            source_org="合成验收机构",
            issued_at="2026-01-02",
            audience="教学验收人员",
        )
        version = completed_version(client, task)
        assert [node["node"] for node in task["nodes"]] == EXPECTED_NODES
        assert all(
            node["status"] == "completed" and node["attempt"] == 1
            for node in task["nodes"]
        )
        for node in task["nodes"]:
            assert node["artifacts"], node
            for artifact in node["artifacts"]:
                result = client.get(artifact["url"])
                assert result.status_code == 200 and result.headers[
                    "content-type"
                ].startswith("application/json")
                assert len(result.content) == artifact["size"]
                assert hashlib.sha256(result.content).hexdigest() == artifact["sha256"]
                assert isinstance(result.json(), dict)
        report = version["import_report"]
        assert report["schema_version"] == 1
        assert report["metadata"] == {
            "source_org": "合成验收机构",
            "issued_at": "2026-01-02",
            "audience": "教学验收人员",
            "parser_mode": "structured",
        }
        assert version["source_url"] == "https://example.org/synthetic-manual"
        assert version["status"] == "draft"
        assert report["index"]["mode"] == "lexical" and report["index"]["indexed"] == 0
        assert (
            report["index"]["expected"]
            == report["index"]["lexical_chunks"]
            == len(version["chunks"])
        )
        assert report["quality"]["blockers"] == []
        assert any("Embedding" in warning for warning in report["quality"]["warnings"])
        assert all(chunk["strategy"] == "structured" for chunk in version["chunks"])
        answer = client.post("/api/qa", json={"question": "管道标记ALPHA"}).json()
        assert all(
            item["version"] != version["id"] for item in answer.get("evidence", [])
        )
        endpoint = f"/api/knowledge/admin/versions/{version['id']}/publish"
        assert client.post(endpoint, json={}, headers=headers).status_code in {409, 422}
        assert (
            client.post(
                endpoint, json={**REVIEW, "assets_checked": False}, headers=headers
            ).status_code
            == 409
        )
        assert (
            client.post(
                endpoint, json={**REVIEW, "source_checked": "yes"}, headers=headers
            ).status_code
            == 422
        )
        assert (
            client.post(
                endpoint, json={**REVIEW, "extra": True}, headers=headers
            ).status_code
            == 422
        )
        assert client.post(endpoint, json=REVIEW, headers=headers).status_code == 200
        published = client.get(f"/api/knowledge/versions/{version['id']}").json()
        assert published["status"] == "published"
        assert (
            published["import_report"]["review"]["checks"]["retrieval_checked"] is True
        )
        assert published["import_report"]["review"]["note"] == REVIEW["note"]
        answer = client.post("/api/qa", json={"question": "管道标记ALPHA"}).json()
        assert any(
            item["version"] == version["id"] for item in answer.get("evidence", [])
        )


def test_draft_preview_is_version_scoped_and_normalizes_curated_aliases():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        first = completed_version(
            client,
            import_file(
                client,
                headers,
                "# 样例术语\n仅作别名验收：HbA1c，别名验收标记FIRST。",
                title="别名样例一",
            ),
        )
        second = completed_version(
            client,
            import_file(
                client,
                headers,
                "# 干扰样例\n饮食与随访，隔离标记SECOND。",
                title="别名样例二",
            ),
        )
        endpoint = f"/api/knowledge/admin/versions/{first['id']}/preview"
        result = client.post(
            endpoint, json={"question": "糖化血红蛋白"}, headers=headers
        )
        assert result.status_code == 200, result.text
        preview = result.json()
        assert preview["mode"] == "lexical" and preview["notice"]
        assert preview["items"] and all(
            item["version"] == first["id"] for item in preview["items"]
        )
        assert "HbA1c" in preview["items"][0]["text"]
        assert all(item["version"] != second["id"] for item in preview["items"])
        terms = first["import_report"]["topics"]["terms"]
        assert any(
            term["name"] == "HbA1c" and term["canonical"] == "糖化血红蛋白"
            for term in terms
        )
        assert (
            client.post(endpoint, json={"question": ""}, headers=headers).status_code
            == 422
        )
        key = client.get(
            f"/api/knowledge/admin/tasks/{first_task_id(client, first['id'])}"
        ).json()["nodes"][0]["artifacts"][0]["key"]
        first_task = first_task_id(client, first["id"])
        second_task = first_task_id(client, second["id"])
        assert (
            client.get(
                f"/api/knowledge/admin/tasks/{second_task}/artifacts/{key}"
            ).status_code
            == 404
        )
        client.cookies.clear()
        assert (
            client.get(
                f"/api/knowledge/admin/tasks/{first_task}/artifacts/{key}"
            ).status_code
            == 401
        )
        assert (
            client.post(endpoint, json={"question": "HbA1c"}, headers=WRITE).status_code
            == 401
        )
        assert client.get(f"/api/knowledge/versions/{first['id']}").status_code == 404
        ordinary = sign_in(client, "pipeline_ordinary", "user")
        assert (
            client.get(
                f"/api/knowledge/admin/tasks/{first_task}/artifacts/{key}"
            ).status_code
            == 403
        )
        assert (
            client.post(
                endpoint, json={"question": "HbA1c"}, headers=ordinary
            ).status_code
            == 403
        )


def first_task_id(client, version_id):
    # 测试只查本测试数据库：不依赖尚未定义的任务列表HTTP接口。
    from sqlalchemy import select

    from diabetes_platform.infrastructure.database.knowledge_tables import (
        ingestion_tasks,
    )

    with client.app.state.services.store.engine.connect() as connection:
        return connection.scalar(
            select(ingestion_tasks.c.id).where(
                ingestion_tasks.c.version_id == version_id
            )
        )


def test_missing_local_image_remains_draft_and_blocks_even_fully_checked_publish():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        task = import_file(
            client, headers, "# 随访样例\n合成正文。\n![缺图](images/not-provided.png)"
        )
        version = completed_version(client, task)
        blockers = version["import_report"]["quality"]["blockers"]
        assert any("图片" in item and "not-provided.png" in item for item in blockers)
        response = client.post(
            f"/api/knowledge/admin/versions/{version['id']}/publish",
            json=REVIEW,
            headers=headers,
        )
        assert response.status_code == 409
        assert (
            client.get(f"/api/knowledge/versions/{version['id']}").json()["status"]
            == "draft"
        )


def test_zip_image_references_have_controlled_assets_and_honest_caption_degradation():
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(
            "manual/guide.md",
            "# 合成随访资料\n## 检查说明\n![合成图](images/chart.png)\n图片仅用于上传关联验收。",
        )
        archive.writestr("manual/images/chart.png", png)
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        version = completed_version(
            client, import_file(client, headers, stream.getvalue(), "manual.zip")
        )
        image = next(asset for asset in version["assets"] if asset["kind"] == "image")
        assert image["source_path"] == "images/chart.png" and image["referenced"]
        assert image["caption_status"] == "not_configured" and image["caption"] == ""
        assert image["url"].startswith(
            f"/api/knowledge/versions/{version['id']}/assets/"
        )
        assert any(image["key"] in chunk["asset_ids"] for chunk in version["chunks"])
        assert image["url"] in version["pages"][0]["text"]
        assert version["import_report"]["quality"]["blockers"] == []
        assert any(
            "视觉模型" in warning
            for warning in version["import_report"]["quality"]["warnings"]
        )
        assert client.get(image["url"]).content == png


@pytest.mark.parametrize(
    "metadata",
    [
        {"category": "commerce"},
        {"strategy": "invented"},
        {"parser_mode": "invented"},
        {"source_url": "https://username:password@example.org"},
    ],
)
def test_import_rejects_unsupported_metadata_contract(metadata):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        response = client.post(
            "/api/knowledge/admin/import",
            data={"title": "合成测试", **metadata},
            files={"file": ("test.md", b"test")},
            headers=headers,
        )
        assert response.status_code == 422, response.text


def test_second_index_batch_failure_cleans_only_failed_version(monkeypatch):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        services = client.app.state.services

        async def controlled_embeddings(texts):
            return [[1.0, 0.5] for _ in texts]

        monkeypatch.setattr(services.embedder, "enabled", True)
        monkeypatch.setattr(
            services.embedder, "identity", "controlled_failure_test_not_semantic"
        )
        monkeypatch.setattr(services.embedder, "embed", controlled_embeddings)
        good = completed_version(
            client,
            import_file(
                client,
                headers,
                "# 受保护版本\n随访测试标记PROTECTED。",
                title="索引保留样例",
            ),
        )
        original_upsert, calls = services.vectors.client.upsert, []

        async def fail_second_batch(*args, **kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise RuntimeError("controlled-provider-secret-do-not-expose")
            return await original_upsert(*args, **kwargs)

        monkeypatch.setattr(services.vectors.client, "upsert", fail_second_batch)
        text = "\n\n".join(
            f"## 独立章节{index}\n随访合成批次数据{index}。" for index in range(40)
        )
        failed = import_file(client, headers, text, title="模拟第2批失败")
        assert failed["status"] == "failed", failed
        assert len(calls) == 2
        assert any(
            node["node"] == "index" and node["status"] == "failed"
            for node in failed["nodes"]
        )
        assert not any(node["node"] == "persist" for node in failed["nodes"])
        assert "provider-secret" not in str(failed)

        async def all_points():
            return await services.vectors.client.scroll(
                services.vectors.collection, limit=1000, with_payload=True
            )

        points, _ = client.portal.call(all_points)
        assert points and all(
            point.payload["version"] == good["id"] for point in points
        )
        assert {str(point.id) for point in points} == {
            chunk["id"] for chunk in good["chunks"]
        }


def test_waiting_parser_resumes_existing_remote_handle_and_preserves_version_identity(
    monkeypatch,
):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        services = client.app.state.services
        handle = {
            "status_url": "http://mineru.test/tasks/controlled",
            "result_url": "http://mineru.test/tasks/controlled/result",
        }
        submissions, observations = [], []

        async def pending_then_completed(
            filename, content, remote=None, on_remote=None, parser_mode="auto"
        ):
            if remote is None:
                submissions.append(filename)
                await on_remote(handle)
                raise RemotePending(handle)
            observations.append(remote)
            assert remote == handle
            return [
                {
                    "page": None,
                    "text": "# 合成恢复资料\n问卷及随访的恢复标记RESUMED。",
                    "parser": "controlled_mineru",
                }
            ], []

        monkeypatch.setattr(services.parser, "parse", pending_then_completed)
        waiting = import_file(
            client, headers, b"%PDF-controlled-waiting", "waiting.pdf"
        )
        assert waiting["status"] == "waiting_remote" and waiting["remote"] == handle
        version_id = waiting["request"]["version_id"]
        assert [node["status"] for node in waiting["nodes"]] == ["completed", "waiting"]
        response = client.post(
            f"/api/knowledge/admin/tasks/{waiting['id']}/resume", headers=headers
        )
        assert response.status_code == 200, response.text
        client.portal.call(services.ingestion.queue.join)
        completed = client.get(f"/api/knowledge/admin/tasks/{waiting['id']}").json()
        assert completed["status"] == "completed"
        assert (
            completed["version_id"] == completed["request"]["version_id"] == version_id
        )
        assert completed["remote"] is None
        assert len(submissions) == 1 and observations == [handle]
        assert [
            (node["attempt"], node["status"])
            for node in completed["nodes"]
            if node["node"] == "parse"
        ] == [(1, "waiting"), (2, "completed")]
        assert [
            (node["attempt"], node["status"])
            for node in completed["nodes"]
            if node["node"] == "validate"
        ] == [(1, "completed"), (2, "completed")]
        assert (
            client.post(
                f"/api/knowledge/admin/tasks/{waiting['id']}/resume", headers=headers
            ).status_code
            == 409
        )


@pytest.mark.parametrize(
    "image_markup",
    ["![缺图][not-defined]", '<img alt="缺图" src="images/missing.png">'],
)
def test_reference_and_html_missing_images_are_publication_blockers(image_markup):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        version = completed_version(
            client, import_file(client, headers, "# 随访合成资料\n" + image_markup)
        )
        assert version["import_report"]["quality"]["blockers"]
        response = client.post(
            f"/api/knowledge/admin/versions/{version['id']}/publish",
            json=REVIEW,
            headers=headers,
        )
        assert response.status_code == 409


def test_pypdf_image_storage_failure_blocks_publication_without_original_markdown_reference(
    monkeypatch,
):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = sign_in(client)
        services = client.app.state.services
        original_put = services.blobs.put

        async def parsed_with_image(
            filename, content, remote=None, on_remote=None, parser_mode="auto"
        ):
            return [{"page": 1, "text": "问卷与随访的合成页面。", "parser": "pypdf"}], [
                {"page": 1, "name": "chart.png", "content": b"image-failure-only"}
            ]

        async def image_only_failure(content, media_type="application/octet-stream"):
            if media_type == "image/png":
                raise OSError("simulated-storage-secret-do-not-expose")
            return await original_put(content, media_type)

        monkeypatch.setattr(services.parser, "parse", parsed_with_image)
        monkeypatch.setattr(services.blobs, "put", image_only_failure)
        version = completed_version(
            client,
            import_file(
                client,
                headers,
                b"%PDF-controlled-image",
                "image.pdf",
                parser_mode="auto",
            ),
        )
        quality = version["import_report"]["quality"]
        assert any("图片" in item for item in quality["blockers"])
        assert any("保存失败" in warning for warning in quality["warnings"])
        assert "storage-secret" not in str(version)
        assert not any(asset["kind"] == "image" for asset in version["assets"])
        assert (
            client.post(
                f"/api/knowledge/admin/versions/{version['id']}/publish",
                json=REVIEW,
                headers=headers,
            ).status_code
            == 409
        )


def test_startup_adds_ingestion_record_tables_without_overwriting_existing_rows():
    """验证本次新增表的兼容创建；不声称验证所有历史数据库版本的迁移。"""
    settings = Settings(mode="demo")
    engine = create_engine("sqlite:///" + settings.personal_db.as_posix())
    added = {"knowledge_ingestion_nodes", "knowledge_import_reports"}
    metadata.create_all(
        engine,
        tables=[table for table in metadata.sorted_tables if table.name not in added],
    )
    owner, document_id, version_id, task_id = [str(uuid4()) for _ in range(4)]
    original_text = "旧流程合成资料的保留标记LEGACY，问卷及随访。"
    original_chunk = {
        "id": str(uuid4()),
        "version": version_id,
        "title": "旧流程保留样例",
        "text": original_text,
        "parent_text": original_text,
        "url": "https://example.org/legacy",
        "strategy": "small_to_big",
        "page": None,
    }
    old_request = {
        "title": "旧流程未完成任务",
        "filename": "old.md",
        "blob": "0" * 32,
        "strategy": "small_to_big",
        "category": "screening",
    }
    with engine.begin() as connection:
        connection.execute(
            insert(users).values(
                id=owner,
                username="legacy_preserved_user",
                password_hash="synthetic-not-for-login",
                display_name="保留用户",
                role="user",
            )
        )
        connection.execute(
            insert(knowledge_documents).values(
                id=document_id, title="旧流程保留样例", active_version=version_id
            )
        )
        connection.execute(
            insert(knowledge_versions).values(
                id=version_id,
                document_id=document_id,
                sha256=hashlib.sha256(original_text.encode()).hexdigest(),
                status="published",
                source_url="https://example.org/legacy",
                source_kind="review_required_upload",
                category="screening",
                pages=[{"page": None, "text": original_text}],
                chunks=[original_chunk],
                assets=[],
                created_at="2026-01-01T00:00:00+00:00",
                reviewed_by=owner,
            )
        )
        connection.execute(
            insert(ingestion_tasks).values(
                id=task_id, owner_id=owner, status="queued", request=old_request
            )
        )
    assert not added & set(inspect(engine).get_table_names())
    engine.dispose()
    with TestClient(create_app(settings)) as client:
        services = client.app.state.services
        assert added <= set(inspect(services.store.engine).get_table_names())
        version = services.knowledge_repo.version(version_id)
        assert version["status"] == "published" and version["reviewed_by"] == owner
        assert (
            version["chunks"] == [original_chunk] and version["import_report"] is None
        )
        assert version["pages"] == [{"page": None, "text": original_text}]
        assert services.knowledge_repo.active_chunks().count(original_chunk) == 1
        task = services.knowledge_repo.task(task_id)
        assert (
            task["status"] == "interrupted"
            and task["request"] == old_request
            and task["nodes"] == []
        )
        with services.store.engine.connect() as connection:
            assert (
                connection.scalar(
                    select(users.c.display_name).where(users.c.id == owner)
                )
                == "保留用户"
            )
