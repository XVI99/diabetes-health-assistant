import json
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.health.extraction import validate_candidate
from diabetes_platform.domain.health.features import feature_names
from diabetes_platform.infrastructure.database.models import (
    assessments,
    sessions,
    users,
)

PASSWORD = "only-for-dev-12345"
WRITE = {"X-Requested-With": "diabetes-ui"}


@contextmanager
def application(tmp_path, gateway=None):
    settings = Settings(mode="demo")
    settings.personal_db = tmp_path / "personal.sqlite"
    with TestClient(create_app(settings=settings, gateway=gateway)) as client:
        yield client


def login(client, name):
    response = client.post(
        "/api/auth/register",
        json={"username": name, "password": PASSWORD},
        headers=WRITE,
    )
    assert response.status_code == 201, response.text
    response = client.post(
        "/api/auth/login", json={"username": name, "password": PASSWORD}, headers=WRITE
    )
    assert response.status_code == 200, response.text
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def sample():
    value = json.loads((ROOT / "examples/assessment.json").read_text(encoding="utf-8"))
    value["consent_to_store"] = True
    return value


def test_cookie_password_session_csrf_and_expiry(tmp_path):
    with application(tmp_path) as client:
        assert client.get("/api/auth/me").status_code == 401
        headers = login(client, "alice")
        assert "diabetes_learn_session" in client.cookies
        assert (
            client.patch(
                "/api/auth/me", json={"display_name": "test"}, headers=WRITE
            ).status_code
            == 403
        )
        assert (
            client.patch(
                "/api/auth/me",
                json={"display_name": "test"},
                headers={**headers, "Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        assert (
            client.patch(
                "/api/auth/me", json={"display_name": "小李"}, headers=headers
            ).status_code
            == 200
        )
        assert client.get("/api/auth/me").json()["display_name"] == "小李"
        store = client.app.state.services.store
        with store.engine.begin() as connection:
            row = connection.execute(select(users)).mappings().one()
            assert PASSWORD not in row["password_hash"]
            session = connection.execute(select(sessions)).mappings().one()
            assert client.cookies["diabetes_learn_session"] not in session["token_hash"]
            connection.execute(update(sessions).values(expires_at=int(time.time()) - 1))
        assert client.get("/api/auth/me").status_code == 401


def test_ownership_guest_persistence_and_delete(tmp_path):
    with application(tmp_path) as client:
        assert (
            client.post("/api/me/assessments", json=sample(), headers=WRITE).status_code
            == 401
        )
        alice = login(client, "alice")
        saved = client.post("/api/me/assessments", json=sample(), headers=alice)
        assert saved.status_code == 201, saved.text
        identifier = saved.json()["record_id"]
        assert client.get("/api/me/assessments").json()["items"][0]["id"] == identifier
        alice_cookie = client.cookies["diabetes_learn_session"]
        client.cookies.clear()
        bob = login(client, "bob")
        assert client.get("/api/me/assessments").json()["items"] == []
        assert client.get("/api/me/assessments/" + identifier).status_code == 404
        assert (
            client.delete("/api/me/assessments/" + identifier, headers=bob).status_code
            == 404
        )
        assert (
            client.post(
                "/api/me/conversations", json={"assessment_id": identifier}, headers=bob
            ).status_code
            == 404
        )
        client.cookies.clear()
        client.cookies.set("diabetes_learn_session", alice_cookie)
        assert client.get("/api/me/assessments/" + identifier).status_code == 200
        assert (
            client.delete(
                "/api/me/assessments/" + identifier, headers=alice
            ).status_code
            == 200
        )
        assert client.get("/api/me/assessments/" + identifier).status_code == 404
        body = sample()
        body["consent_to_store"] = False
        assert (
            client.post("/api/me/assessments", json=body, headers=alice).status_code
            == 422
        )
        body = sample()
        body["user_id"] = "bob"
        assert (
            client.post("/api/me/assessments", json=body, headers=alice).status_code
            == 422
        )


def test_history_is_persistent_and_model_versions_not_mixed(tmp_path):
    with application(tmp_path) as client:
        headers = login(client, "alice")
        a = client.post("/api/me/assessments", json=sample(), headers=headers).json()[
            "record_id"
        ]
        body = sample()
        body["features"]["BMI"] = 26.5
        b = client.post("/api/me/assessments", json=body, headers=headers).json()[
            "record_id"
        ]
        result = client.get(f"/api/me/assessments/compare?left={a}&right={b}").json()
        assert result["comparable"] and result["changes"][0]["field"] == "BMI"
        store = client.app.state.services.store
        record = store.assessment(client.get("/api/auth/me").json()["id"], b)
        record["result"]["prediction"]["model_version"] = "another-model"
        with store.engine.begin() as connection:
            connection.execute(
                update(assessments)
                .where(assessments.c.id == b)
                .values(result=record["result"])
            )
        assert (
            client.get(f"/api/me/assessments/compare?left={a}&right={b}").json()[
                "score_delta"
            ]
            is None
        )
    with application(tmp_path) as restarted:
        response = restarted.post(
            "/api/auth/login",
            json={"username": "alice", "password": PASSWORD},
            headers=WRITE,
        )
        assert response.status_code == 200
        assert len(restarted.get("/api/me/assessments").json()["items"]) == 2


class RecordingGateway:
    def __init__(self):
        self.contexts = []

    async def generate(self, task, question, context, sources):
        self.contexts.append(context)
        return {"answer": "受控回答", "citations": [sources[0]["id"]]}


def test_conversation_owner_context_revision_and_erasure(tmp_path):
    gateway = RecordingGateway()
    with application(tmp_path, gateway) as client:
        headers = login(client, "alice")
        store = client.app.state.services.store
        user_id = client.get("/api/auth/me").json()["id"]
        conversation = client.post(
            "/api/me/conversations", json={}, headers=headers
        ).json()["id"]
        client.app.state.services.health.mode = (
            "live"  # The injected gateway cannot make cloud calls.
        )
        for question in ("BMI怎么填写？", "心理不适天数怎么填写？"):
            response = client.post(
                f"/api/me/conversations/{conversation}/messages",
                json={
                    "question": question,
                    "model_consent": {
                        "accepted": True,
                        "notice_id": client.get("/api/qa/disclosure").json()[
                            "notice_id"
                        ],
                        "scopes": ["question", "history"],
                    },
                },
                headers=headers,
            )
            assert response.status_code == 200, response.text
        assert len(gateway.contexts[-1]["history"]) == 2
        assert (
            len(
                client.get(f"/api/me/conversations/{conversation}/messages").json()[
                    "items"
                ]
            )
            == 4
        )
        with pytest.raises(AppError, match="已更新"):
            store.append_turn(
                user_id, conversation, 0, "旧请求", {"answer": "不能覆盖"}
            )
        cookie = client.cookies["diabetes_learn_session"]
        client.cookies.clear()
        other = login(client, "bob")
        assert (
            client.get(f"/api/me/conversations/{conversation}/messages").status_code
            == 404
        )
        assert (
            client.delete(
                f"/api/me/conversations/{conversation}", headers=other
            ).status_code
            == 404
        )
        client.cookies.clear()
        client.cookies.set("diabetes_learn_session", cookie)
        assert client.delete("/api/me/data", headers=headers).status_code == 200
        assert client.get("/api/me/conversations").json()["items"] == []


def test_partial_extraction_never_defaults_unknowns_or_predicts(tmp_path):
    candidate = {"features": {name: None for name in feature_names()}, "conflicts": []}
    candidate["features"]["BMI"] = 23.75
    result = validate_candidate(candidate)
    assert result["features"]["HighBP"] is None and len(result["missing_fields"]) == 15
    candidate["conflicts"] = ["BMI"]
    with pytest.raises(AppError):
        validate_candidate(candidate)
    candidate["conflicts"] = []
    candidate["features"]["Age"] = 45
    with pytest.raises(AppError):
        validate_candidate(candidate)
    with application(tmp_path) as client:
        headers = login(client, "alice")
        result = client.post(
            "/api/me/extraction",
            json={"text": "我的BMI是23.75", "consent_to_send": True},
            headers=headers,
        )
        assert result.status_code == 200 and result.json()["status"] == "unavailable"
        assert client.get("/api/me/assessments").json()["items"] == []


def test_login_rejects_role_injection_and_logout_revokes_session(tmp_path):
    with application(tmp_path) as client:
        response = client.post(
            "/api/auth/register",
            json={"username": "alice", "password": PASSWORD, "role": "admin"},
            headers=WRITE,
        )
        assert response.status_code == 422
        headers = login(client, "alice")
        assert client.get("/api/auth/me").json()["role"] == "user"
        response = client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "wrong-but-long-enough"},
            headers=WRITE,
        )
        assert response.status_code == 401
        assert (
            client.post("/api/auth/logout", json={}, headers=headers).status_code == 200
        )
        assert client.get("/api/auth/me").status_code == 401


def test_bound_conversation_uses_server_saved_version_and_rejects_unknown_schema(
    tmp_path,
):
    with application(tmp_path) as client:
        headers = login(client, "alice")
        saved = client.post(
            "/api/me/assessments", json=sample(), headers=headers
        ).json()["record_id"]
        services = client.app.state.services
        user_id = client.get("/api/auth/me").json()["id"]
        row = services.store.assessment(user_id, saved)
        row["result"]["prediction"]["model_version"] = "historical-model"
        row["result"]["prediction"]["score"] = 0.123
        with services.store.engine.begin() as connection:
            connection.execute(
                update(assessments)
                .where(assessments.c.id == saved)
                .values(result=row["result"])
            )
        conversation = client.post(
            "/api/me/conversations", json={"assessment_id": saved}, headers=headers
        ).json()["id"]
        gateway = RecordingGateway()
        services.health.gateway = gateway
        services.health.mode = "live"
        response = client.post(
            f"/api/me/conversations/{conversation}/messages",
            json={
                "question": "如何理解这次BMI相关问卷分数？",
                "model_consent": {
                    "accepted": True,
                    "notice_id": client.get("/api/qa/disclosure").json()["notice_id"],
                    "scopes": ["question", "assessment"],
                },
            },
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert gateway.contexts[-1]["prediction"]["score"] == 0.123
        assert gateway.contexts[-1]["prediction"]["model_version"] == "historical-model"
        row["result"]["prediction"]["schema_version"] = "unsupported-schema"
        with services.store.engine.begin() as connection:
            connection.execute(
                update(assessments)
                .where(assessments.c.id == saved)
                .values(result=row["result"])
            )
        assert (
            client.post(
                f"/api/me/conversations/{conversation}/messages",
                json={"question": "再解释BMI"},
                headers=headers,
            ).status_code
            == 409
        )


def test_unsaved_assessment_stays_out_of_personal_history(tmp_path):
    with application(tmp_path) as client:
        login(client, "alice")
        body = sample()
        del body["consent_to_store"]
        assert client.post("/api/assessment", json=body).status_code == 200
        assert client.get("/api/me/assessments").json()["items"] == []


def test_controlled_extraction_returns_unknowns_without_saving_or_predicting(tmp_path):
    class CandidateGateway:
        async def generate(self, task, question, context, sources):
            assert task == "extract"
            return {
                "features": {
                    name: 23.75 if name == "BMI" else None for name in feature_names()
                },
                "conflicts": [],
            }

    with application(tmp_path, CandidateGateway()) as client:
        headers = login(client, "alice")
        response = client.post(
            "/api/me/extraction",
            json={"text": "BMI是23.75", "consent_to_send": True},
            headers=headers,
        )
        assert response.status_code == 200
        result = response.json()
        assert result["status"] == "needs_clarification"
        assert (
            len(result["missing_fields"]) == 15 and result["features"]["HighBP"] is None
        )
        assert client.get("/api/me/assessments").json()["items"] == []
        assert (
            client.post(
                "/api/me/extraction",
                json={"text": "BMI是23.75", "consent_to_send": False},
                headers=headers,
            ).status_code
            == 422
        )


def test_message_pagination_and_delete_unbinds_assessment(tmp_path):
    with application(tmp_path) as client:
        headers = login(client, "alice")
        saved = client.post(
            "/api/me/assessments", json=sample(), headers=headers
        ).json()["record_id"]
        conversation = client.post(
            "/api/me/conversations", json={"assessment_id": saved}, headers=headers
        ).json()["id"]
        user_id = client.get("/api/auth/me").json()["id"]
        store = client.app.state.services.store
        for revision in range(16):
            store.append_turn(
                user_id,
                conversation,
                revision,
                f"test-{revision}",
                {"status": "demo_excerpt", "answer": "受控分页数据", "evidence": []},
            )
        first = client.get(
            f"/api/me/conversations/{conversation}/messages?limit=30&offset=0"
        ).json()["items"]
        second = client.get(
            f"/api/me/conversations/{conversation}/messages?limit=30&offset=30"
        ).json()["items"]
        assert [row["sequence"] for row in first + second] == list(range(32))
        assert (
            client.delete(f"/api/me/assessments/{saved}", headers=headers).status_code
            == 200
        )
        assert (
            client.get("/api/me/conversations").json()["items"][0]["assessment_id"]
            is None
        )
        assert (
            client.delete(
                f"/api/me/conversations/{conversation}", headers=headers
            ).status_code
            == 200
        )
        assert (
            client.get(f"/api/me/conversations/{conversation}/messages").status_code
            == 404
        )
