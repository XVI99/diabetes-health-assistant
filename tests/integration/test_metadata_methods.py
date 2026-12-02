"""Authoritative SQL catalog, ambiguity, permissions and stale retrieval guards."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.analytics.metadata_contract import exact_dimension_matches
from diabetes_platform.infrastructure.analytics.store import (
    AnalyticsRepository,
    catalog_tables,
    write_snapshot,
)
from diabetes_platform.infrastructure.database.models import users

WRITE = {"X-Requested-With": "diabetes-ui"}
ROWS = [
    {
        "day": "2026-10-01",
        "channel": channel,
        "age_band": "60岁及以上",
        "screenings": number,
        "marked": 2,
        "followups": 1,
    }
    for channel, number in [("社区", 10), ("门诊", 20), ("线上", 30)]
]


def prepare(settings):
    write_snapshot(
        settings.analytics_write_url,
        ROWS,
        "synthetic_demo",
        date(2026, 10, 1),
        "合成元数据验收",
    )


def session(client, role="admin"):
    body = {"username": "metadata_test", "password": "metadata-test-only-123"}
    assert (
        client.post("/api/auth/register", json=body, headers=WRITE).status_code == 201
    )
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(update(users).values(role=role))
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def test_catalog_is_persisted_with_actual_values_and_tamper_is_rejected():
    settings = Settings(mode="demo")
    prepare(settings)
    repo = AnalyticsRepository(settings.analytics_read_url)
    try:
        catalog = repo.catalog()
        assert catalog["origin"] == "sqlite"
        assert len(catalog["fields"]) == 6 and len(catalog["metrics"]) == 5
        matches = exact_dimension_matches(
            "社区卫生服务筛查中60岁及以上人群", catalog["values"]
        )
        assert {(row["field"], row["value"]) for row in matches} == {
            ("channel", "社区"),
            ("age_band", "60岁及以上"),
        }
    finally:
        repo.close()
    # Use an independent operator engine; the online repo itself is query-only.
    from sqlalchemy import create_engine

    writer = create_engine(settings.analytics_write_url)
    with writer.begin() as connection:
        connection.execute(
            update(catalog_tables[2])
            .where(catalog_tables[2].c.name == "screenings")
            .values(
                definition={
                    **catalog["metrics"]["screenings"],
                    "expression": "SELECT password_hash FROM users",
                }
            )
        )
    writer.dispose()
    repo = AnalyticsRepository(settings.analytics_read_url)
    try:
        with pytest.raises(AppError, match="哈希校验"):
            repo.catalog()
    finally:
        repo.close()


def test_metadata_endpoints_require_role_and_confirm_alias_before_bound_sql():
    settings = Settings(mode="demo")
    prepare(settings)
    with TestClient(create_app(settings)) as client:
        body = {"question": "社区卫生服务筛查人次", "method": "bm25"}
        assert (
            client.post(
                "/api/analytics/metadata/search", json=body, headers=WRITE
            ).status_code
            == 401
        )
        headers = session(client)
        result = client.post(
            "/api/analytics/metadata/search", json=body, headers=headers
        )
        assert result.status_code == 200, result.text
        assert result.json()["alignment"]["selected"] == {"channel": "社区"}
        assert all("bm25" in item["routes"] for item in result.json()["items"])
        query = {
            "question": body["question"],
            "start": "2026-10-01",
            "end": "2026-10-01",
            "metric": "screenings",
            "group_by": "none",
            "metadata_method": "bm25",
        }
        response = client.post("/api/analytics/query", json=query, headers=headers)
        assert response.status_code == 200, response.text
        data = response.json()
        assert (
            data["parameters"]["channel"] == "社区" and data["rows"][0]["value"] == 10
        )
        assert data["schema"]["matched_metadata"][0]["definition"]
        assert (
            data["dimension_alignment"]["decisions"][0]["method"]
            == "sql_catalog_exact_alias"
        )
        ambiguous = client.post(
            "/api/analytics/query",
            json={**query, "question": "社区与门诊筛查比较"},
            headers=headers,
        )
        assert ambiguous.status_code == 422
        preview = client.post(
            "/api/analytics/metadata/search",
            json={**body, "question": "社区与门诊筛查比较"},
            headers=headers,
        ).json()
        assert (
            preview["alignment"]["ambiguous"] and not preview["alignment"]["selected"]
        )
        # A broad semantic match is a suggestion, not a silently added WHERE.
        unknown = client.post(
            "/api/analytics/metadata/search",
            json={**body, "question": "卫生站人群"},
            headers=headers,
        ).json()
        assert unknown["alignment"]["selected"] == {}
        assert (
            client.post(
                "/api/analytics/metadata/search",
                json={**body, "method": "tei_base"},
                headers=headers,
            ).status_code
            == 503
        )
        assert (
            client.post(
                "/api/analytics/metadata/search",
                json={**body, "method": "http://other-server"},
                headers=headers,
            ).status_code
            == 422
        )
        with client.app.state.services.store.engine.begin() as connection:
            connection.execute(update(users).values(role="user"))
        assert (
            client.post(
                "/api/analytics/metadata/compare", json=body, headers=headers
            ).status_code
            == 403
        )


def test_index_refreshes_after_snapshot_change_and_filters_foreign_es_hits():
    settings = Settings(mode="demo")
    prepare(settings)
    with TestClient(create_app(settings)) as client:
        headers = session(client)
        index = client.app.state.services.metadata_index
        old_version = index.version
        changed = [{**row, "channel": "新渠道"} for row in ROWS[:1]]
        write_snapshot(
            settings.analytics_write_url,
            changed,
            "synthetic_demo",
            date(2026, 10, 1),
            "更新合成快照",
        )
        response = client.post(
            "/api/analytics/metadata/search",
            json={"question": "新渠道筛查", "method": "sql_exact"},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert index.version != old_version and response.json()["alignment"][
            "selected"
        ] == {"channel": "新渠道"}
        assert not any(row["value"] == "社区" for row in index.catalog["values"])

        class ControlledES:
            async def search(self, **kwargs):
                assert kwargs["query"]["bool"]["filter"] == [
                    {"term": {"snapshot": index.version}}
                ]
                return {
                    "hits": {"hits": [{"_id": "stale-or-foreign-id", "_score": 100}]}
                }

            async def close(self):
                pass

        index.es = ControlledES()
        assert client.portal.call(index.recall, "新渠道", "elasticsearch") == []


def test_negated_dimension_mentions_never_become_positive_where_filters():
    settings = Settings(mode="demo")
    prepare(settings)
    with TestClient(create_app(settings)) as client:
        headers = session(client)
        query = {
            "start": "2026-10-01",
            "end": "2026-10-01",
            "metric": "screenings",
            "metadata_method": "bm25",
        }
        for question in ("排除社区筛查", "非社区人次", "社区以外的筛查人次"):
            result = client.post(
                "/api/analytics/query",
                json={**query, "question": question},
                headers=headers,
            )
            assert result.status_code == 422 and "否定" in result.json()["error"]
            preview = client.post(
                "/api/analytics/metadata/search",
                json={"question": question, "method": "bm25"},
                headers=headers,
            ).json()
            assert (
                preview["alignment"]["selected"] == {}
                and "否定" in preview["alignment"]["notice"]
            )
        positive = client.post(
            "/api/analytics/query",
            json={**query, "question": "社区筛查人次，不代表诊断"},
            headers=headers,
        )
        assert positive.status_code == 200 and positive.json()["rows"][0]["value"] == 10
