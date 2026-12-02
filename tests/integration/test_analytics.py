# 第4阶段实现；对应讲解见 doc/04 阶段教程。
import json
from copy import deepcopy
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text, update
from sqlalchemy.exc import SQLAlchemyError

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.analytics.catalog import expected_sql
from diabetes_platform.domain.analytics.sql_policy import validate_sql
from diabetes_platform.infrastructure.analytics.store import (
    validate_rows,
    write_snapshot,
)
from diabetes_platform.infrastructure.database.models import users
from diabetes_platform.schemas.analytics import AnalyticsQuery

WRITE = {"X-Requested-With": "diabetes-ui"}


def source_rows():
    return json.loads((ROOT / "data/demo_daily.json").read_text(encoding="utf-8"))


def setup(settings):
    return write_snapshot(
        settings.analytics_write_url,
        source_rows(),
        "synthetic_demo",
        date(2026, 10, 21),
        "synthetic-only-test-data",
    )


def signin(client, role):
    body = {"username": "analyst_test", "password": "only-for-tests-123"}
    assert (
        client.post("/api/auth/register", json=body, headers=WRITE).status_code == 201
    )
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(update(users).values(role=role))
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def query(**changes):
    return {
        "question": "按渠道统计筛查人次",
        "start": "2026-10-01",
        "end": "2026-10-07",
        "metric": "screenings",
        "group_by": "channel",
        **changes,
    }


def test_import_rejects_bad_grain_counts_and_dates_before_replacement():
    rows = source_rows()
    for bad in (
        rows + [deepcopy(rows[0])],
        [{**rows[0], "marked": rows[0]["screenings"] + 1}],
        [{**rows[0], "screenings": True}],
        [{**rows[0], "day": "2026-10-22"}],
        [{**rows[0], "channel": " "}],
    ):
        with pytest.raises(AppError):
            validate_rows(bad, date(2026, 10, 21))
    validate_rows(rows, date(2026, 10, 21))


def test_sql_ast_rejects_exfiltration_mutation_and_wrong_semantics():
    expected, _ = expected_sql(AnalyticsQuery.model_validate(query()))
    assert validate_sql(expected, expected)
    candidates = [
        "DROP TABLE health_daily",
        "SELECT password_hash FROM users",
        expected + "; DELETE FROM health_daily",
        expected.replace("SUM(screenings)", "AVG(screenings)"),
        expected.replace("day >= :start", "day >= :wrong"),
        expected.replace("LIMIT 200", "LIMIT 10000"),
        "SELECT * FROM health_daily",
    ]
    for candidate in candidates:
        with pytest.raises(AppError):
            validate_sql(candidate, expected)


def test_query_reconciles_with_manual_aggregate_and_readonly_engine():
    settings = Settings(mode="demo")
    setup(settings)
    with TestClient(create_app(settings)) as client:
        assert (
            client.post("/api/analytics/query", json=query(), headers=WRITE).status_code
            == 401
        )
        headers = signin(client, "admin")
        result = client.post("/api/analytics/query", json=query(), headers=headers)
        assert result.status_code == 200, result.text
        data = result.json()
        expected = {}
        for row in source_rows():
            if "2026-10-01" <= row["day"] <= "2026-10-07":
                expected[row["channel"]] = (
                    expected.get(row["channel"], 0) + row["screenings"]
                )
        assert {r["label"]: r["value"] for r in data["rows"]} == expected
        assert data["source"]["source"] == "synthetic_demo"
        assert set(data["schema"]["fields"]) == {"day", "channel", "screenings"}
        assert data["trace"][1]["mode"] == "deterministic_template_not_llm"
        with pytest.raises(SQLAlchemyError):
            with client.app.state.services.analytics_repo.engine.begin() as connection:
                connection.execute(text("DELETE FROM health_daily"))
        bad = client.post(
            "/api/analytics/query", json=query(channel="不存在的渠道"), headers=headers
        )
        assert bad.status_code == 422


def test_weighted_rate_empty_period_permission_and_compare():
    settings = Settings(mode="demo")
    setup(settings)
    with TestClient(create_app(settings)) as client:
        headers = signin(client, "user")
        assert (
            client.post("/api/analytics/catalog", json={}, headers=headers).status_code
            == 403
        )
        with client.app.state.services.store.engine.begin() as connection:
            connection.execute(update(users).values(role="admin"))
        value = client.post(
            "/api/analytics/query",
            json=query(metric="followup_rate", group_by="none"),
            headers=headers,
        ).json()["rows"][0]["value"]
        rows = [r for r in source_rows() if r["day"] <= "2026-10-07"]
        assert value == pytest.approx(
            sum(r["followups"] for r in rows) / sum(r["marked"] for r in rows)
        )
        empty = client.post(
            "/api/analytics/query",
            json=query(start="2027-01-01", end="2027-01-02", group_by="none"),
            headers=headers,
        ).json()
        assert empty["status"] == "no_data" and empty["rows"][0]["value"] is None
        comparison = client.post(
            "/api/analytics/compare",
            json={
                "baseline": query(),
                "report": query(start="2026-10-08", end="2026-10-14"),
            },
            headers=headers,
        )
        assert comparison.status_code == 200, comparison.text
        for row in comparison.json()["differences"]:
            assert row["delta"] == row["report"] - row["baseline"]
        assert (
            client.post(
                "/api/analytics/query", json=query(end="2027-01-02"), headers=headers
            ).status_code
            == 422
        )


def test_live_sql_bounded_correction_with_controlled_gateway():
    class ControlledSQL:
        calls = 0

        async def generate(self, task, question, context, sources):
            assert task in {"sql", "sql_correct"} and not sources
            self.calls += 1
            return {
                "sql": "DELETE FROM health_daily"
                if self.calls == 1
                else context["required_sql_shape"]
            }

    settings = Settings(mode="demo")
    setup(settings)
    gateway = ControlledSQL()
    with TestClient(create_app(settings, gateway=gateway)) as client:
        headers = signin(client, "admin")
        client.app.state.services.data_agent.mode = "live"
        result = client.post("/api/analytics/query", json=query(), headers=headers)
        assert result.status_code == 200, result.text
        assert gateway.calls == 2
        assert result.json()["trace"][1]["attempts"] == 2


def test_unimported_business_db_is_explicitly_unavailable():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers = signin(client, "admin")
        assert (
            client.post("/api/analytics/catalog", json={}, headers=headers).status_code
            == 503
        )
        assert client.get("/health").status_code == 200


def test_bad_replacement_preserves_snapshot_and_changed_snapshot_rejects_query():
    from diabetes_platform.infrastructure.analytics.store import AnalyticsRepository

    settings = Settings(mode="demo")
    setup(settings)
    repo = AnalyticsRepository(settings.analytics_read_url)
    try:
        original = repo.info()
        bad = source_rows()
        bad.append(deepcopy(bad[0]))
        with pytest.raises(AppError):
            write_snapshot(
                settings.analytics_write_url,
                bad,
                "synthetic_demo",
                date(2026, 10, 21),
                "invalid-replacement",
            )
        assert repo.info() == original
    finally:
        repo.close()

    class ChangingGateway:
        async def generate(self, task, question, context, sources):
            rows = source_rows()
            rows[0]["screenings"] += 1
            write_snapshot(
                settings.analytics_write_url,
                rows,
                "synthetic_demo",
                date(2026, 10, 21),
                "changed-during-query",
            )
            return {"sql": context["required_sql_shape"]}

    with TestClient(create_app(settings, gateway=ChangingGateway())) as client:
        headers = signin(client, "admin")
        client.app.state.services.data_agent.mode = "live"
        response = client.post("/api/analytics/query", json=query(), headers=headers)
        assert response.status_code == 409
