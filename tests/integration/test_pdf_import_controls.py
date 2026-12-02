"""HTTP contracts for native PDF inspection, dedup, password resume and cancel."""

import asyncio
import hashlib
from threading import Event

from fastapi.testclient import TestClient
from sqlalchemy import update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.infrastructure.database.models import users
from diabetes_platform.infrastructure.documents.contracts import ParsedDocument

WRITE = {"X-Requested-With": "diabetes-ui"}


def reviewer(client):
    credentials = {"username": "pdf_reviewer", "password": "synthetic-pdf-test-123"}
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
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def pdf(password=None):
    import pymupdf

    with pymupdf.open() as document:
        document.new_page().insert_text(
            (40, 40), "Synthetic PDF source marker 6.2 mmol/L"
        )
        return document.tobytes(
            **(
                {
                    "encryption": pymupdf.PDF_ENCRYPT_AES_256,
                    "owner_pw": "owner-test",
                    "user_pw": password,
                }
                if password
                else {}
            )
        )


def submit(client, headers, data, **options):
    response = client.post(
        "/api/knowledge/admin/import",
        headers=headers,
        data={"title": "PDF测试", "parser_mode": "auto", **options},
        files={"file": ("test.pdf", data)},
    )
    assert response.status_code == 202, response.text
    client.portal.call(client.app.state.services.ingestion.queue.join)
    return client.get("/api/knowledge/admin/tasks/" + response.json()["id"]).json()


def test_native_preflight_metadata_preview_dedup_and_reviewer_only():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = reviewer(client)
        content = pdf()
        task = submit(client, headers, content)
        assert task["status"] == "completed", task
        version = client.get(f"/api/knowledge/versions/{task['version_id']}").json()
        assert version["import_report"]["pdf"]["inspection"]["page_count"] == 1
        assert version["sha256"] == hashlib.sha256(content).hexdigest()
        preview_url = (
            f"/api/knowledge/admin/versions/{task['version_id']}/pdf/pages/1/preview"
        )
        assert client.get(preview_url).content.startswith(b"\x89PNG")
        assert submit(client, headers, content)["id"] == task["id"]
        client.cookies.clear()
        assert client.get(preview_url).status_code == 401


def test_public_password_resume_keeps_original_and_does_not_persist_password():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = reviewer(client)
        task = submit(client, headers, pdf("pdf-secret-test-456"))
        assert task["status"] == "waiting_password", task
        response = client.post(
            f"/api/knowledge/admin/tasks/{task['id']}/resume",
            headers=headers,
            json={"pdf_password": "pdf-secret-test-456"},
        )
        assert response.status_code == 200, response.text
        client.portal.call(client.app.state.services.ingestion.queue.join)
        task = client.get(f"/api/knowledge/admin/tasks/{task['id']}").json()
        assert task["status"] == "completed", task
        services = client.app.state.services
        assert b"pdf-secret-test-456" not in services.settings.personal_db.read_bytes()
        raw_task = services.knowledge_repo.task(task["id"])
        assert raw_task["request"]["original_blob"] != raw_task["request"]["blob"]


def test_cancel_running_preserved_and_does_not_kill_worker(monkeypatch):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = reviewer(client)
        services = client.app.state.services
        entered = Event()
        original = services.parser.parse

        async def waiting(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(services.parser, "parse", waiting)
        response = client.post(
            "/api/knowledge/admin/import",
            headers=headers,
            data={"title": "Cancel"},
            files={"file": ("test.pdf", pdf())},
        )
        assert entered.wait(5)
        task_id = response.json()["id"]
        response = client.post(
            f"/api/knowledge/admin/tasks/{task_id}/cancel", headers=headers
        )
        assert response.status_code == 200, response.text
        client.portal.call(services.ingestion.queue.join)
        assert services.knowledge_repo.task(task_id)["status"] == "canceled"
        monkeypatch.setattr(services.parser, "parse", original)
        assert submit(client, headers, pdf())["status"] == "completed"


def test_reprocess_corrections_create_new_draft_and_verify_original_hash(monkeypatch):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = reviewer(client)
        services = client.app.state.services
        from diabetes_platform.infrastructure.documents.structured import (
            apply_corrections,
        )

        async def controlled(*args, options=None, **kwargs):
            result = ParsedDocument(
                [
                    {
                        "page": 1,
                        "text": "Before correction",
                        "blocks": [
                            {
                                "id": "p1-b0",
                                "page": 1,
                                "type": "text",
                                "text": "Before correction",
                                "order": 0,
                            }
                        ],
                    }
                ],
                [],
            )
            if options and options.get("corrections"):
                apply_corrections(result, options["corrections"])
            return result

        monkeypatch.setattr(services.parser, "parse", controlled)
        task = submit(client, headers, pdf())
        response = client.post(
            f"/api/knowledge/admin/tasks/{task['id']}/reprocess",
            headers=headers,
            json={
                "note": "Correct against source",
                "corrections": [{"block_id": "p1-b0", "text": "After correction"}],
            },
        )
        assert response.status_code == 202, response.text
        client.portal.call(services.ingestion.queue.join)
        new_task = services.knowledge_repo.task(response.json()["id"])
        assert new_task["status"] == "completed", new_task
        assert new_task["version_id"] != task["version_id"]
        version = services.knowledge_repo.version(new_task["version_id"])
        assert (
            version["status"] == "draft"
            and version["pages"][0]["text"] == "After correction"
        )
        assert (
            services.knowledge_repo.version(task["version_id"])["pages"][0]["text"]
            == "Before correction"
        )
