"""Independent business totals, native async reads, ambiguity and publication guards."""

import asyncio
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from omegaconf import OmegaConf
from sqlalchemy import create_engine, select, text, update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.analytics.meta_builder import (
    DEFAULT_CONFIG,
    QueryPublication,
)
from diabetes_platform.infrastructure.analytics.store import write_snapshot
from diabetes_platform.infrastructure.database.models import users
from scripts.build_metadata import build

WRITE = {"X-Requested-With": "diabetes-ui"}
ROWS = [
    {
        "day": "2026-10-01",
        "channel": "社区",
        "age_band": "40–59岁",
        "screenings": 100,
        "marked": 20,
        "followups": 10,
    },
    {
        "day": "2026-10-01",
        "channel": "社区",
        "age_band": "60岁及以上",
        "screenings": 10,
        "marked": 4,
        "followups": 1,
    },
    {
        "day": "2026-10-01",
        "channel": "门诊",
        "age_band": "40–59岁",
        "screenings": 200,
        "marked": 25,
        "followups": 6,
    },
    {
        "day": "2026-10-02",
        "channel": "社区",
        "age_band": "40–59岁",
        "screenings": 50,
        "marked": 0,
        "followups": 0,
    },
]


def prepare():
    settings = Settings(mode="demo")
    write_snapshot(
        settings.analytics_write_url,
        ROWS,
        "synthetic_demo",
        date(2026, 10, 14),
        "独立汇总验算样本，无患者资料",
    )
    return settings


def signin(client):
    body = {"username": "workflow_test", "password": "workflow-test-only-123"}
    assert (
        client.post("/api/auth/register", json=body, headers=WRITE).status_code == 201
    )
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(update(users).values(role="admin"))
    login = client.post("/api/auth/login", json=body, headers=WRITE).json()
    return {**WRITE, "X-CSRF-Token": login["csrf"]}


@pytest.mark.parametrize(
    "metric,numerator,denominator",
    [
        ("screenings", "screenings", None),
        ("marked", "marked", None),
        ("followups", "followups", None),
        ("mark_rate", "marked", "screenings"),
        ("followup_rate", "followups", "marked"),
    ],
)
@pytest.mark.parametrize("group", ["none", "day", "channel", "age_band"])
def test_star_joins_reconcile_with_independent_rows(
    metric, numerator, denominator, group
):
    settings = prepare()
    with TestClient(create_app(settings)) as client:
        headers = signin(client)
        body = {
            "question": "已确认的队列汇总",
            "metric": metric,
            "start": "2026-10-01",
            "end": "2026-10-02",
            "group_by": group,
            "layout": "warehouse",
            "metadata_method": "bm25",
        }
        response = client.post("/api/analytics/query", json=body, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        expected = {}
        for row in ROWS:
            key = row[group] if group != "none" else "全部"
            n, d = expected.get(key, (0, 0))
            expected[key] = (
                n + row[numerator],
                d + (row[denominator] if denominator else 0),
            )
        for row in result["rows"]:
            n, d = expected[row.get("label", "全部")]
            value = n / d if denominator and d else None if denominator else n
            assert (
                row["value"] == pytest.approx(value)
                if value is not None
                else row["value"] is None
            )
        assert "JOIN wh_date" in result["sql"]
        assert result["explain"]["checked"]
        assert result["environment"]["dialect"] == "sqlite"
        assert {node["node"] for node in result["workflow"]} >= {
            "recall_columns",
            "recall_metrics",
            "recall_values",
            "filter_table",
            "validate_sql",
        }


def test_natural_planning_executes_with_confirmed_scope_and_clarifies_bad_requests():
    settings = prepare()
    with TestClient(create_app(settings)) as client:
        headers = signin(client)
        body = {"question": "2026年10月1日至2日社区的随访比例，按年龄组统计"}
        plan = client.post(
            "/api/analytics/natural/plan", json=body, headers=headers
        ).json()
        assert plan["status"] == "ready_for_confirmation", plan
        assert (
            plan["plan"]["metric"] == "followup_rate"
            and plan["plan"]["channel"] == "社区"
        )
        result = client.post(
            "/api/analytics/natural/query", json=body, headers=headers
        ).json()
        assert {r["label"]: r["value"] for r in result["result"]["rows"]} == {
            "40–59岁": 0.5,
            "60岁及以上": 0.25,
        }
        for question in [
            "社区筛查人次",
            "本月确诊率",
            "本月筛查人次同比",
            "本月排除社区的筛查人次",
            "本月华北的筛查人次",
            "本月按性别统计筛查人次",
            "本月筛查量和随访量",
            "本月各渠道按年龄统计筛查人次",
        ]:
            response = client.post(
                "/api/analytics/natural/query",
                json={"question": question},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["status"] == "needs_clarification" and data["plan"] is None, (
                question
            )
        assert (
            client.post(
                "/api/analytics/natural/plan", json=body, headers=WRITE
            ).status_code
            == 403
        )


def test_bad_yaml_does_not_replace_published_warehouse(tmp_path):
    settings = prepare()
    wrong = OmegaConf.load(DEFAULT_CONFIG)
    wrong.metrics[0].columns = ["wh_screening.marked"]
    path = tmp_path / "bad.yaml"
    OmegaConf.save(wrong, path)
    engine = create_engine(settings.analytics_write_url)
    with engine.connect() as connection:
        previous = connection.execute(select(QueryPublication.catalog_sha)).scalar_one()
    with pytest.raises(AppError, match="指标字段依赖"):
        build(settings.analytics_write_url, path)
    with engine.connect() as connection:
        assert (
            connection.execute(select(QueryPublication.catalog_sha)).scalar_one()
            == previous
        )
        assert (
            connection.execute(
                text("SELECT SUM(screenings) FROM wh_screening")
            ).scalar_one()
            == 360
        )
    engine.dispose()


def test_model_pruning_and_repair_are_bounded_by_confirmed_policy():
    class Gateway:
        def __init__(self):
            self.sql_calls = 0
            self.bad_pruning = False

        async def generate(self, task, question, context, sources):
            if task == "retrieval_expand":
                return {
                    "fields": ["随访", "标记"],
                    "metrics": ["随访记录比例"],
                    "values": ["社区"],
                }
            if task == "schema_filter":
                return {"tables": ["users"] if self.bad_pruning else [], "metrics": []}
            self.sql_calls += 1
            return {
                "sql": "SELECT * FROM users"
                if self.sql_calls == 1
                else context["required_sql_shape"]
            }

    gateway = Gateway()
    settings = prepare()
    with TestClient(create_app(settings, gateway=gateway)) as client:
        headers = signin(client)
        client.app.state.services.data_agent.mode = "live"
        body = {
            "question": "社区随访比例",
            "start": "2026-10-01",
            "end": "2026-10-02",
            "metric": "followup_rate",
            "layout": "warehouse",
            "enhance_retrieval": True,
            "metadata_method": "bm25",
        }
        response = client.post("/api/analytics/query", json=body, headers=headers)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["rows"][0]["value"] == pytest.approx(11 / 24)
        assert gateway.sql_calls == 2 and any(
            s["node"] == "correct_sql" for s in data["workflow"]
        )
        assert "wh_followup" in data["schema"]["tables"]
        assert (
            "wh_screening.screenings"
            not in data["schema"]["tables"]["wh_screening"]["columns"]
        )
        gateway.bad_pruning = True
        assert (
            client.post("/api/analytics/query", json=body, headers=headers).status_code
            == 422
        )


def test_native_async_sessions_are_independent_and_read_only():
    settings = prepare()
    with TestClient(create_app(settings)) as client:
        repo = client.app.state.services.analytics_repo

        async def reads():
            values = await asyncio.gather(
                *(
                    repo.aexecute(
                        "SELECT SUM(screenings) AS value FROM health_daily", {}
                    )
                    for _ in range(8)
                )
            )
            assert all(value[0]["value"] == 360 for value in values)
            with pytest.raises(AppError):
                await repo.aexecute("DELETE FROM health_daily", {})
            assert (await repo.aquery_catalog())["tables"]["wh_screening"][
                "primary_key"
            ] == ["day", "channel", "age_band"]

        client.portal.call(reads)


def test_evaluation_corpus_planning_expectations():
    settings = prepare()
    cases = json.loads(
        (ROOT / "data/evaluation/analytics_cases.json").read_text(encoding="utf-8")
    )
    with TestClient(create_app(settings)) as client:
        headers = signin(client)
        for case in cases:
            response = client.post(
                "/api/analytics/natural/plan",
                json={
                    "question": case["question"],
                    "reference_date": case["reference_date"],
                },
                headers=headers,
            )
            assert response.status_code == 200, (case["id"], response.text)
            data = response.json()
            assert data["status"] == case["status"], (case["id"], data)
            if case.get("expected"):
                for key, value in case["expected"].items():
                    assert data["plan"][key] == value, (case["id"], key, data)


def test_running_node_progress_is_visible_before_database_finishes():
    import time

    settings = prepare()
    with TestClient(create_app(settings)) as client:
        headers = signin(client)
        repo = client.app.state.services.analytics_repo
        original = repo.aexecute
        gate = asyncio.Event()

        async def blocked(sql, parameters):
            await gate.wait()
            return await original(sql, parameters)

        repo.aexecute = blocked
        body = {
            "question": "筛查量",
            "metric": "screenings",
            "start": "2026-10-01",
            "end": "2026-10-02",
            "metadata_method": "bm25",
            "layout": "warehouse",
        }
        created = client.post(
            "/api/agent/runs", json={"kind": "query", "request": body}, headers=headers
        ).json()
        try:
            pending = None
            for _ in range(100):
                pending = client.get("/api/agent/runs/" + created["id"]).json()
                if any(
                    event["node"] == "readonly_execution"
                    and event["state"] == "running"
                    for event in pending["events"]
                ):
                    break
                time.sleep(0.02)
            assert pending["state"] == "running" and pending["result"] is None
            assert pending["events"][-1]["node"] == "readonly_execution"
            assert pending["events"][-1]["state"] == "running"
        finally:
            client.portal.call(gate.set)
