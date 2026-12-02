# 第8阶段实现；对应讲解见 doc/08 阶段教程。
import json
import sqlite3
from uuid import uuid4

import pytest
from diabetes_platform.infrastructure.database.models import users
from fastapi.testclient import TestClient
from scripts.backup_learning import backup, restore
from sqlalchemy import update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings

WRITE = {"X-Requested-With": "diabetes-ui"}


def test_trace_readiness_and_admin_metrics(tmp_path):
    with TestClient(create_app(Settings(mode="demo"))) as client:
        trace = str(uuid4())
        result = client.get("/ready", headers={"X-Request-ID": trace})
        assert result.status_code == 200 and result.headers["x-request-id"] == trace
        assert client.get("/api/ops/metrics").status_code == 401
        body = {"username": "ops_admin", "password": "only-for-ops-test-123"}
        assert client.post("/api/auth/register", json=body, headers=WRITE).status_code == 201
        assert client.post("/api/auth/login", json=body, headers=WRITE).status_code == 200
        assert client.get("/api/ops/metrics").status_code == 403
        with client.app.state.services.store.engine.begin() as connection:
            connection.execute(update(users).where(users.c.username == "ops_admin").values(role="admin"))
        value = client.get("/api/ops/metrics").json()
        assert value["http_total"] >= 5 and "single_process" in value["scope"]
        assert "password" not in json.dumps(value)


def test_bounded_auth_requests_and_capacity():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        for _ in range(20):
            assert client.post("/api/auth/login", json={}, headers=WRITE).status_code == 422
        assert client.post("/api/auth/login", json={}, headers=WRITE).status_code == 429
        client.app.state.telemetry.active = 32
        assert client.get("/health").status_code == 429
        client.app.state.telemetry.active = 0


@pytest.mark.parametrize("session_table", ["sessions", "login_sessions"])
def test_backup_restore_hashes_no_env_no_sessions_and_no_overwrite(tmp_path, session_table):
    root = tmp_path / "learning"
    artifacts = root / "artifacts"
    artifacts.mkdir(parents=True)
    with sqlite3.connect(artifacts / "personal.sqlite") as connection:
        connection.execute(f"CREATE TABLE {session_table} (token TEXT)")
        connection.execute(f"INSERT INTO {session_table} VALUES ('controlled-session-secret')")
        connection.execute("CREATE TABLE owned_records (value TEXT)")
        connection.execute("INSERT INTO owned_records VALUES ('synthetic-record')")
    with sqlite3.connect(artifacts / "analytics.sqlite") as connection:
        connection.execute("CREATE TABLE aggregate_data (value INTEGER)")
        connection.execute("INSERT INTO aggregate_data VALUES (42)")
    (root / ".env").write_text("not-for-backup", encoding="utf-8")
    (artifacts / "knowledge_uploads").mkdir()
    (artifacts / "knowledge_uploads/example.txt").write_text("synthetic knowledge", encoding="utf-8")
    output = artifacts / "backups/check1"
    with pytest.raises(ValueError):
        backup(root, output, False)
    manifest = backup(root, output, True)
    assert not any(".env" in name for name in manifest["files"])
    result = restore(root, output, artifacts / "restore-checks/check1")
    assert result["sessions"] == 0 and result["database_integrity"] == "ok"
    with pytest.raises(ValueError):
        restore(root, output, artifacts / "restore-checks/check1")
    (output / "knowledge_uploads/example.txt").write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="hash"):
        restore(root, output, artifacts / "restore-checks/check2")
    with pytest.raises(ValueError):
        restore(root, output, root / "outside")
