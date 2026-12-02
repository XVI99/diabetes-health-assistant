import time
import asyncio
from contextlib import contextmanager

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.infrastructure.database.models import sessions, users
from diabetes_platform.infrastructure.database.private_files import (
    file_grants,
    private_files,
)
from diabetes_platform.infrastructure.security.file_cipher import MAX_FILE_BYTES
from diabetes_platform.infrastructure.security.key_service import create_key_app

WRITE = {"X-Requested-With": "diabetes-ui"}
REPORT = b"Synthetic private health report: never use in a public index."


def account(client, name):
    credentials = {"username": name, "password": "only-test-password123"}
    assert (
        client.post("/api/auth/register", json=credentials, headers=WRITE).status_code
        == 201
    )
    user = client.post("/api/auth/login", json=credentials, headers=WRITE).json()
    token = client.cookies["diabetes_learn_session"]
    return {
        "id": user["id"],
        "token": token,
        "headers": {**WRITE, "X-CSRF-Token": user["csrf"]},
    }


def use(client, user):
    client.cookies.clear()
    client.cookies.set("diabetes_learn_session", user["token"])


@contextmanager
def application(tmp_path):
    settings = Settings(mode="demo")
    settings.private_key_service_url = "http://keys.test"
    with TestClient(create_app(settings=settings)) as client:
        app = create_key_app(
            settings.personal_db,
            tmp_path / "vault.sqlite",
            AESGCM.generate_key(bit_length=256),
        )
        with TestClient(app) as keys:
            client.app.state.services.file_keys.transport = httpx.ASGITransport(app=app)
            yield client, keys, client.app.state.services


def upload(client, actor, content=REPORT):
    use(client, actor)
    return client.post(
        "/api/me/files",
        headers=actor["headers"],
        data={"consent_to_store": "true"},
        files={"file": ("private-name.txt", content)},
    )


def download(client, actor, file_id):
    use(client, actor)
    return client.post(f"/api/me/files/{file_id}/content", headers=actor["headers"])


def pdf_content(password=None):
    import pymupdf

    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 50), "Synthetic report GLU 6.2 mmol/L")
        options = (
            {
                "encryption": pymupdf.PDF_ENCRYPT_AES_256,
                "owner_pw": "owner-test",
                "user_pw": password,
            }
            if password
            else {}
        )
        return pdf.tobytes(**options)


def finish_private(client, services):
    async def settle():
        await asyncio.gather(*list(services.personal_parsing.active.values()))

    client.portal.call(settle)


def test_personal_pdf_separate_consent_encrypted_result_and_revoke(tmp_path):
    with application(tmp_path) as (client, keys, services):
        alice, bob = account(client, "alice"), account(client, "bob")
        file_id = upload(client, alice, pdf_content()).json()["id"]
        before = len(services.knowledge_repo.active_chunks())
        path = f"/api/me/files/{file_id}/parses"
        assert (
            client.post(
                path, json={"consent": False}, headers=alice["headers"]
            ).status_code
            == 422
        )
        response = client.post(path, json={"consent": True}, headers=alice["headers"])
        assert response.status_code == 202, response.text
        job = response.json()
        finish_private(client, services)
        rows = client.get(path).json()["items"]
        assert rows[0]["status"] == "completed", rows
        result_path = f"{path}/{job['id']}/result"
        result = client.post(result_path, headers=alice["headers"])
        assert result.status_code == 200, result.text
        assert "6.2 mmol/L" in result.text
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["provenance"]["cloud_processing"] is False
        encrypted = services.private_blobs.root / services.private_blobs.object_key(
            alice["id"], job["id"]
        )
        assert encrypted.is_file() and b"6.2 mmol/L" not in encrypted.read_bytes()
        assert b"6.2 mmol/L" not in services.settings.personal_db.read_bytes()
        assert len(services.knowledge_repo.active_chunks()) == before
        assert (
            client.post(
                f"/api/me/files/{file_id}/grants",
                headers=alice["headers"],
                json={
                    "recipient_username": "bob",
                    "consent": True,
                },
            ).status_code
            == 201
        )
        use(client, bob)
        assert (
            client.post(
                path, json={"consent": True}, headers=bob["headers"]
            ).status_code
            == 404
        )
        assert client.post(result_path, headers=bob["headers"]).status_code == 404
        # The key service itself rejects a view-only recipient using a real parse consent ID.
        assert (
            keys.post(
                f"/keys/{file_id}/parse",
                headers={
                    "Authorization": "Bearer " + bob["token"],
                    "X-CSRF-Token": bob["headers"]["X-CSRF-Token"],
                    "X-Parse-Consent": job["id"],
                },
            ).status_code
            == 404
        )
        use(client, alice)
        assert (
            client.delete(f"{path}/{job['id']}", headers=alice["headers"]).status_code
            == 200
        )
        assert not encrypted.exists()
        assert client.post(result_path, headers=alice["headers"]).status_code == 403
        assert (
            keys.post(
                f"/keys/{file_id}/parse",
                headers={
                    "Authorization": "Bearer " + alice["token"],
                    "X-CSRF-Token": alice["headers"]["X-CSRF-Token"],
                    "X-Parse-Consent": job["id"],
                },
            ).status_code
            == 403
        )


def test_personal_pdf_password_never_persisted_and_delete_cleans_artifacts(tmp_path):
    with application(tmp_path) as (client, _keys, services):
        alice = account(client, "alice")
        file_id = upload(client, alice, pdf_content("VerySecretPDF-test-X!23")).json()[
            "id"
        ]
        path = f"/api/me/files/{file_id}/parses"
        response = client.post(path, json={"consent": True}, headers=alice["headers"])
        finish_private(client, services)
        rows = client.get(path).json()["items"]
        assert (
            rows[0]["status"] == "failed"
            and rows[0]["error_code"] == "password_required"
        )
        response = client.post(
            path,
            json={"consent": True, "pdf_password": "VerySecretPDF-test-X!23"},
            headers=alice["headers"],
        )
        finish_private(client, services)
        job_id = response.json()["id"]
        assert (
            b"VerySecretPDF-test-X!23" not in services.settings.personal_db.read_bytes()
        )
        artifact = services.private_blobs.root / services.private_blobs.object_key(
            alice["id"], job_id
        )
        assert artifact.exists()
        assert (
            client.delete(
                f"/api/me/files/{file_id}", headers=alice["headers"]
            ).status_code
            == 200
        )
        assert not artifact.exists()
        assert client.post(
            f"{path}/{job_id}/result", headers=alice["headers"]
        ).status_code in {403, 404}


def test_personal_pdf_expiry_blocks_key_and_result(tmp_path):
    from diabetes_platform.infrastructure.database.private_parsing import parse_jobs

    with application(tmp_path) as (client, keys, services):
        alice = account(client, "alice")
        file_id = upload(client, alice, pdf_content()).json()["id"]
        path = f"/api/me/files/{file_id}/parses"
        job = client.post(path, json={"consent": True}, headers=alice["headers"]).json()
        finish_private(client, services)
        with services.store.engine.begin() as connection:
            connection.execute(
                update(parse_jobs)
                .where(parse_jobs.c.id == job["id"])
                .values(expires_at=int(time.time()) - 1)
            )
        assert (
            client.post(
                f"{path}/{job['id']}/result", headers=alice["headers"]
            ).status_code
            == 403
        )
        assert (
            keys.post(
                f"/keys/{file_id}/parse",
                headers={
                    "Authorization": "Bearer " + alice["token"],
                    "X-CSRF-Token": alice["headers"]["X-CSRF-Token"],
                    "X-Parse-Consent": job["id"],
                },
            ).status_code
            == 403
        )


def test_personal_duplicate_scope_does_not_reveal_other_users(tmp_path):
    with application(tmp_path) as (client, _keys, _services):
        alice, bob = account(client, "alice"), account(client, "bob")
        first = upload(client, alice).json()
        repeated = upload(client, alice).json()
        other = upload(client, bob).json()
        assert repeated["id"] == first["id"] and repeated["reused"]
        assert other["id"] != first["id"]


def test_owner_consent_grantee_revoke_and_public_isolation(tmp_path):
    with application(tmp_path) as (client, keys, services):
        assert client.get("/api/me/files").status_code == 401
        alice, bob, eve = [account(client, name) for name in ("alice", "bob", "eve")]
        before = len(services.knowledge_repo.active_chunks())
        response = upload(client, alice)
        assert response.status_code == 201, response.text
        file_id = response.json()["id"]
        object_path = services.private_blobs.root / services.private_blobs.object_key(
            alice["id"], file_id
        )
        assert object_path.is_file() and REPORT not in object_path.read_bytes()
        assert REPORT not in services.settings.personal_db.read_bytes()
        assert b"private-name" not in services.settings.personal_db.read_bytes()
        assert download(client, alice, file_id).content == REPORT
        assert download(client, bob, file_id).status_code == 404
        assert client.get("/api/me/files").json()["items"] == []
        # Application administrators have no personal-file bypass.
        with services.store.engine.begin() as connection:
            connection.execute(
                update(users).where(users.c.id == bob["id"]).values(role="admin")
            )
        assert download(client, bob, file_id).status_code == 404
        use(client, alice)
        grant = client.post(
            f"/api/me/files/{file_id}/grants",
            headers=alice["headers"],
            json={
                "recipient_username": "bob",
                "expires_in_minutes": 10,
                "consent": True,
            },
        )
        assert grant.status_code == 201, grant.text
        previous_grant = grant.json()["id"]
        grant = client.post(
            f"/api/me/files/{file_id}/grants",
            headers=alice["headers"],
            json={
                "recipient_username": "bob",
                "expires_in_minutes": 10,
                "consent": True,
            },
        )
        assert grant.status_code == 201
        with services.store.engine.connect() as connection:
            assert (
                connection.execute(
                    select(file_grants.c.revoked_at).where(
                        file_grants.c.id == previous_grant,
                    )
                ).scalar_one()
                is not None
            )
        assert download(client, bob, file_id).content == REPORT
        assert len(client.get("/api/me/files").json()["items"]) == 1
        assert download(client, eve, file_id).status_code == 404
        # Key service independently validates identity and current authorization.
        key_headers = {
            "Authorization": "Bearer " + bob["token"],
            "X-CSRF-Token": bob["headers"]["X-CSRF-Token"],
        }
        assert (
            keys.post(f"/keys/{file_id}/read", headers=key_headers).status_code == 200
        )
        assert (
            keys.post(
                f"/keys/{file_id}/read",
                headers={**key_headers, "X-CSRF-Token": "wrong"},
            ).status_code
            == 403
        )
        use(client, alice)
        assert (
            client.delete(
                f"/api/me/files/{file_id}/grants/{grant.json()['id']}",
                headers=alice["headers"],
            ).status_code
            == 200
        )
        assert download(client, bob, file_id).status_code == 404
        assert (
            keys.post(f"/keys/{file_id}/read", headers=key_headers).status_code == 404
        )
        assert len(services.knowledge_repo.active_chunks()) == before
        use(client, alice)
        events = client.get(f"/api/me/files/{file_id}/audit").json()["items"]
        assert any(event["outcome"] == "denied" for event in events)
        assert REPORT.decode() not in str(events)


def test_expiry_tampering_session_and_key_service_enforce_access(tmp_path, monkeypatch):
    with application(tmp_path) as (client, _keys, services):
        alice, bob = account(client, "alice"), account(client, "bob")
        file_id = upload(client, alice).json()["id"]
        grant = client.post(
            f"/api/me/files/{file_id}/grants",
            headers=alice["headers"],
            json={
                "recipient_username": "bob",
                "expires_in_minutes": 1,
                "consent": True,
            },
        ).json()
        with services.store.engine.begin() as connection:
            connection.execute(
                update(file_grants)
                .where(file_grants.c.id == grant["id"])
                .values(expires_at=int(time.time()) - 1)
            )
        assert download(client, bob, file_id).status_code == 404
        # Even if the application-side access check is skipped, the key service denies Bob.
        row = services.file_repo.owner_file(alice["id"], file_id)
        with monkeypatch.context() as context:
            context.setattr(services.file_repo, "access", lambda *args: row)
            assert download(client, bob, file_id).status_code == 404
        object_path = services.private_blobs.root / services.private_blobs.object_key(
            alice["id"], file_id
        )
        envelope = bytearray(object_path.read_bytes())
        envelope[-1] ^= 1
        object_path.write_bytes(envelope)
        failure = download(client, alice, file_id)
        assert failure.status_code == 409 and REPORT not in failure.content
        with services.store.engine.begin() as connection:
            connection.execute(update(sessions).values(expires_at=0))
        assert download(client, alice, file_id).status_code == 401


def test_denial_validation_csrf_limits_and_delete(tmp_path):
    with application(tmp_path) as (client, keys, services):
        alice, bob = account(client, "alice"), account(client, "bob")
        use(client, alice)
        no_consent = client.post(
            "/api/me/files",
            headers=alice["headers"],
            data={"consent_to_store": "false"},
            files={"file": ("x.txt", REPORT)},
        )
        assert no_consent.status_code == 422
        assert (
            client.post(
                "/api/me/files",
                headers=WRITE,
                data={"consent_to_store": "true"},
                files={"file": ("x", REPORT)},
            ).status_code
            == 403
        )
        assert upload(client, alice, b"x" * (MAX_FILE_BYTES + 1)).status_code == 413
        assert upload(client, alice, b"\x00\xff\x80").status_code == 422
        file_id = upload(client, alice).json()["id"]
        for extra in (
            {"consent": False},
            {"consent": 1},
            {"purpose": "cloud_qa"},
            {"owner_id": bob["id"]},
            {"expires_in_minutes": 10081},
        ):
            response = client.post(
                f"/api/me/files/{file_id}/grants",
                headers=alice["headers"],
                json={"recipient_username": "bob", "consent": True, **extra},
            )
            assert response.status_code == 422, response.text
        use(client, bob)
        assert (
            client.delete(
                f"/api/me/files/{file_id}", headers=bob["headers"]
            ).status_code
            == 404
        )
        use(client, alice)
        response = client.delete(f"/api/me/files/{file_id}", headers=alice["headers"])
        assert response.status_code == 200, response.text
        assert download(client, alice, file_id).status_code == 404
        assert list(services.private_blobs.root.rglob("*.enc")) == []
        assert (
            keys.post(
                f"/keys/{file_id}/read",
                headers={
                    "Authorization": "Bearer " + alice["token"],
                    "X-CSRF-Token": alice["headers"]["X-CSRF-Token"],
                },
            ).status_code
            == 404
        )


def test_key_service_missing_or_down_never_stores_plaintext(tmp_path):
    with application(tmp_path) as (client, _keys, services):
        alice = account(client, "alice")
        services.file_keys.url = ""
        assert upload(client, alice).status_code == 503
        assert not services.file_repo.owned_ids(alice["id"])
        services.file_keys.url = "http://keys.test"
        services.file_keys.transport = httpx.MockTransport(
            lambda request: httpx.Response(503)
        )
        assert upload(client, alice).status_code == 503
        with services.store.engine.connect() as connection:
            assert (
                connection.execute(select(private_files.c.state)).scalar_one()
                == "deleted"
            )
        assert not services.private_blobs.root.exists()


def test_erasing_data_removes_personal_files_and_grants(tmp_path):
    with application(tmp_path) as (client, _keys, services):
        alice = account(client, "alice")
        file_id = upload(client, alice).json()["id"]
        response = client.delete("/api/me/data", headers=alice["headers"])
        assert response.status_code == 200, response.text
        assert download(client, alice, file_id).status_code == 404
        assert list(services.private_blobs.root.rglob("*.enc")) == []
