"""Two account roles retain CSRF checks and owner isolation."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.models import sessions, users
from diabetes_platform.infrastructure.database.personal import PersonalStore

WRITE = {"X-Requested-With": "diabetes-ui"}
PASSWORD = "synthetic-account-roles-123"


def login(client, username, role="user"):
    client.cookies.clear()
    credentials = {"username": username, "password": PASSWORD}
    assert (
        client.post("/api/auth/register", json=credentials, headers=WRITE).status_code
        == 201
    )
    client.app.state.services.store.set_role(username, role)
    response = client.post("/api/auth/login", json=credentials, headers=WRITE)
    assert response.status_code == 200
    assert response.json()["role"] == role
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


@pytest.mark.parametrize("legacy_role", ["reviewer", "analyst"])
def test_existing_management_roles_merge_once_and_revoke_old_sessions(
    tmp_path, legacy_role
):
    path = tmp_path / "legacy.sqlite"
    store = PersonalStore(path)
    old = store.register("old_manager", "unused-test-hash")
    ordinary = store.register("ordinary", "unused-test-hash")
    store.create_session(old["id"], "legacy-token", "legacy-csrf")
    store.create_session(ordinary["id"], "user-token", "user-csrf")
    with store.engine.begin() as connection:
        connection.execute(
            update(users).where(users.c.id == old["id"]).values(role=legacy_role)
        )
    store.close()
    migrated = PersonalStore(path)
    try:
        assert migrated.user_by_name("old_manager")["role"] == "admin"
        assert migrated.principal("user-token")["role"] == "user"
        with pytest.raises(AppError) as rejected:
            migrated.principal("legacy-token")
        assert rejected.value.status == 401
        migrated.create_session(old["id"], "new-token", "new-csrf")
    finally:
        migrated.close()
    reopened = PersonalStore(path)
    try:
        assert reopened.principal("new-token")["role"] == "admin"
    finally:
        reopened.close()


def test_role_assignment_rejects_unknown_roles_and_invalidates_changed_identity(
    tmp_path,
):
    store = PersonalStore(tmp_path / "roles.sqlite")
    try:
        user = store.register("ordinary", "unused-test-hash")
        store.create_session(user["id"], "first-token", "first-csrf")
        with pytest.raises(AppError):
            store.set_role("ordinary", "reviewer")
        assert store.principal("first-token")["role"] == "user"
        store.set_role("ordinary", "admin")
        with pytest.raises(AppError):
            store.principal("first-token")
        store.create_session(user["id"], "admin-token", "admin-csrf")
        store.set_role("ordinary", "admin")
        assert store.principal("admin-token")["role"] == "admin"
        store.set_role("ordinary", "user")
        with pytest.raises(AppError):
            store.principal("admin-token")
        with store.engine.connect() as connection:
            assert connection.execute(select(sessions)).first() is None
    finally:
        store.close()


def test_one_admin_role_controls_all_management_surfaces_and_not_other_users():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = login(client, "ordinary")
        conversation = client.post(
            "/api/me/conversations", json={"title": "owner only"}, headers=headers
        )
        assert conversation.status_code == 201
        conversation_id = conversation.json()["id"]
        for path in (
            "/api/knowledge/admin/versions",
            "/api/graph/admin/candidates",
            "/api/ops/metrics",
        ):
            assert client.get(path).status_code == 403, path
        assert client.post("/api/analytics/catalog", headers=headers).status_code == 403
        assert (
            client.get(
                "/api/agent/runs/00000000-0000-0000-0000-000000000001"
            ).status_code
            == 403
        )

        admin_headers = login(client, "manager", "admin")
        for path in (
            "/api/knowledge/admin/versions",
            "/api/graph/admin/candidates",
            "/api/ops/metrics",
        ):
            assert client.get(path).status_code == 200, path
        assert client.post("/api/analytics/catalog", headers=WRITE).status_code == 403
        # Missing analytics data may return 503, but the admin passes the role gate.
        assert (
            client.post("/api/analytics/catalog", headers=admin_headers).status_code
            != 403
        )
        assert (
            client.get(f"/api/me/conversations/{conversation_id}/messages").status_code
            == 404
        )
