# 第6阶段实现；对应讲解见 doc/06 阶段教程。
from diabetes_platform.infrastructure.database.models import users
from fastapi.testclient import TestClient
from sqlalchemy import update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings

WRITE = {"X-Requested-With": "diabetes-ui"}


class ControlledDriver:
    def __init__(self):
        self.claims = {}
        self.closed = False
        self.fail_retire = False
        self.hook = None

    async def execute_query(self, query, parameters_=None, **kwargs):
        query = query.text
        parameters = parameters_ or {}
        if query.startswith("SHOW CONSTRAINTS"):
            return (
                [{"name": "health_entity_id"}, {"name": "health_claim_id"}],
                None,
                [],
            )
        if query.startswith("CREATE CONSTRAINT"):
            return ([], None, [])
        if query.startswith("MERGE"):
            assert "$subject_name" in query and parameters["subject_name"] not in query
            self.claims[parameters["id"]] = {**parameters, "status": "published"}
            return ([{"id": parameters["id"]}], None, [])
        if "SET c.status='retired'" in query:
            if self.fail_retire:
                raise RuntimeError(
                    "controlled transport failure, not a real Neo4j server"
                )
            self.claims[parameters["id"]]["status"] = "retired"
            return ([], None, [])
        if query.startswith("MATCH (a:HealthEntity)"):
            if self.hook:
                self.hook()
            rows = [
                {"id": identifier}
                for identifier, value in self.claims.items()
                if value["status"] == "published"
                and value["version"] in parameters["versions"]
                and any(
                    term in (value["subject_name"] + value["object_name"]).lower()
                    for term in parameters["terms"]
                )
            ]
            return (rows, None, [])
        raise AssertionError("unexpected Cypher")

    async def close(self):
        self.closed = True


def reviewer(client):
    body = {"username": "graph_reviewer", "password": "only-for-tests-123"}
    client.post("/api/auth/register", json=body, headers=WRITE)
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(update(users).values(role="admin"))
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def candidate(client, headers):
    text = "合成概念甲与合成概念乙有关，仅用于软件测试，不能当医学依据。"
    task = client.post(
        "/api/knowledge/admin/import",
        data={"title": "合成图谱测试"},
        files={"file": ("test.md", text.encode())},
        headers=headers,
    ).json()
    client.portal.call(client.app.state.services.ingestion.queue.join)
    version = client.get("/api/knowledge/admin/tasks/" + task["id"]).json()[
        "version_id"
    ]
    chunk = client.get("/api/knowledge/versions/" + version).json()["chunks"][0]
    return {
        "version_id": version,
        "chunk_id": chunk["id"],
        "quote": text,
        "subject": {"name": "合成概念甲", "kind": "concept"},
        "predicate": "related_information",
        "object": {"name": "合成概念乙", "kind": "concept"},
    }


def publish_source(client, headers, body):
    review = {
        "source_checked": True,
        "content_checked": True,
        "assets_checked": True,
        "retrieval_checked": True,
        "warnings_acknowledged": True,
        "note": "合成图谱来源软件测试",
    }
    assert (
        client.post(
            "/api/knowledge/admin/versions/" + body["version_id"] + "/publish",
            json=review,
            headers=headers,
        ).status_code
        == 200
    )


def test_review_source_version_graph_fusion_and_retirement():
    settings = Settings(mode="demo")
    settings.graph_rag_enabled = True
    driver = ControlledDriver()
    with TestClient(create_app(settings, graph_driver=driver)) as client:
        headers = reviewer(client)
        body = candidate(client, headers)
        bad = {**body, "quote": "这是凭空编造的原文证据"}
        assert (
            client.post(
                "/api/graph/admin/candidates", json=bad, headers=headers
            ).status_code
            == 422
        )
        row = client.post(
            "/api/graph/admin/candidates", json=body, headers=headers
        ).json()
        assert row["status"] == "draft"
        assert (
            client.post(
                "/api/graph/admin/candidates/" + row["id"] + "/publish",
                json={},
                headers=headers,
            ).status_code
            == 409
        )
        publish_source(client, headers, body)
        assert (
            client.post(
                "/api/graph/admin/candidates/" + row["id"] + "/publish",
                json={},
                headers=headers,
            ).status_code
            == 200
        )
        found = client.post(
            "/api/graph/search", json={"question": "合成概念甲"}
        ).json()["items"]
        assert (
            len(found) == 1
            and found[0]["quote"] == body["quote"]
            and found[0]["source_chunk"] == body["chunk_id"]
        )
        answer = client.post(
            "/api/qa",
            json={
                "question": "合成概念甲",
                "model_consent": {
                    "accepted": True,
                    "notice_id": client.get("/api/qa/disclosure").json()["notice_id"],
                    "scopes": ["question"],
                },
            },
        ).json()
        assert any(source["id"].startswith("graph:") for source in answer["evidence"])
        driver.hook = lambda: client.app.state.services.knowledge_repo.retire(
            body["version_id"]
        )
        assert (
            client.post("/api/graph/search", json={"question": "合成概念甲"}).json()[
                "items"
            ]
            == []
        )
    assert driver.closed


def test_relational_retirement_filters_remote_orphan_and_permissions():
    driver = ControlledDriver()
    with TestClient(create_app(Settings(mode="demo"), graph_driver=driver)) as client:
        assert client.get("/api/graph/admin/candidates").status_code == 401
        headers = reviewer(client)
        body = candidate(client, headers)
        publish_source(client, headers, body)
        row = client.post(
            "/api/graph/admin/candidates", json=body, headers=headers
        ).json()
        client.post(
            "/api/graph/admin/candidates/" + row["id"] + "/publish",
            json={},
            headers=headers,
        )
        driver.fail_retire = True
        result = client.post(
            "/api/graph/admin/candidates/" + row["id"] + "/retire",
            json={},
            headers=headers,
        )
        assert result.status_code == 200 and result.json()["graph_sync"] == "pending"
        assert driver.claims[row["id"]]["status"] == "published"
        assert (
            client.post("/api/graph/search", json={"question": "合成概念甲"}).json()[
                "items"
            ]
            == []
        )
        client.cookies.clear()
        assert client.get("/api/graph/admin/candidates").status_code == 401
        assert (
            client.post(
                "/api/graph/search",
                json={"question": "合成概念甲", "cypher": "MATCH (n) RETURN n"},
            ).status_code
            == 422
        )


def test_auxiliary_extraction_is_draft_only_and_disabled_graph_is_explicit():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        assert not client.get("/api/graph/status").json()["enabled_by_configuration"]
        assert (
            client.post(
                "/api/graph/search", json={"question": "合成概念甲"}
            ).status_code
            == 503
        )
        headers = reviewer(client)
        body = candidate(client, headers)

        class ControlledExtractor:
            async def generate(self, task, question, context, sources):
                assert task == "graph_extract" and sources
                return {
                    "candidates": [
                        {
                            key: value
                            for key, value in body.items()
                            if key != "version_id"
                        }
                    ]
                }

        client.app.state.services.graph.gateway = ControlledExtractor()
        result = client.post(
            "/api/graph/admin/extract",
            json={"version_id": body["version_id"], "consent_to_send": True},
            headers=headers,
        )
        assert result.status_code == 200, result.text
        assert result.json()["items"][0]["status"] == "draft"
        assert (
            client.post(
                "/api/graph/admin/extract",
                json={"version_id": body["version_id"], "consent_to_send": False},
                headers=headers,
            ).status_code
            == 422
        )
