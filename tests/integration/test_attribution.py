# 第5阶段实现；对应讲解见 doc/05 阶段教程。
import json
from datetime import date

from diabetes_platform.infrastructure.analytics.store import write_snapshot
from diabetes_platform.infrastructure.database.models import users
from fastapi.testclient import TestClient
from sqlalchemy import update

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings

WRITE = {"X-Requested-With": "diabetes-ui"}


def application():
    settings = Settings(mode="demo")
    write_snapshot(
        settings.analytics_write_url,
        json.loads((ROOT / "data/demo_daily.json").read_text(encoding="utf-8")),
        "synthetic_demo",
        date(2026, 10, 21),
        "synthetic-attribution-test",
    )
    return create_app(settings)


def login(client):
    body = {"username": "attribution_test", "password": "only-for-tests-123"}
    assert client.post("/api/auth/register", json=body, headers=WRITE).status_code == 201
    with client.app.state.services.store.engine.begin() as connection:
        connection.execute(update(users).values(role="admin"))
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


def request(metric="followups", strategy="auto"):
    base = {
        "question": "同口径随访统计变化",
        "metric": metric,
        "group_by": "none",
        "start": "2026-10-01",
        "end": "2026-10-07",
    }
    return {
        "baseline": base,
        "report": {**base, "start": "2026-10-08", "end": "2026-10-14"},
        "strategy": strategy,
        "dimension": "channel",
        "top_k": 2,
    }


def test_agents_cooperate_without_extra_llm_and_reconcile_all_strategies():
    with TestClient(application()) as client:
        headers = login(client)

        class NoExtraModel:
            async def generate(self, *args):
                raise AssertionError("已确认组件不应重复调用模型")

        services = client.app.state.services
        services.data_agent.mode = "live"
        services.data_agent.gateway = NoExtraModel()
        for metric, strategy in [("followups", "product"), ("screenings", "additive"), ("followup_rate", "ratio")]:
            response = client.post("/api/analytics/attribution", json=request(metric, strategy), headers=headers)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["status"] == "completed"
            assert result["reconciliation"]["exact_rational"]
            assert abs(sum(r["value"] for r in result["contributions"]) - result["delta"]) < 1e-9
            assert result["source"]["source"] == "synthetic_demo"
        assert (
            client.post(
                "/api/analytics/attribution", json=request("screenings", "product"), headers=headers
            ).status_code
            == 422
        )


def test_business_overview_scope_source_reconciliation_and_no_data():
    with TestClient(application()) as client:
        body = {"start": "2026-10-01", "end": "2026-10-07", "channel": "社区", "age_band": None}
        assert client.post("/api/analytics/overview", json=body, headers=WRITE).status_code == 401
        headers = login(client)
        response = client.post("/api/analytics/overview", json=body, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["filters"]["channel"] == "社区" and len(result["channels"]) == 1
        assert result["source"] == "synthetic_demo"
        for group in ("daily", "channels", "ages"):
            for metric in ("screenings", "marked", "followups"):
                assert sum(row[metric] for row in result[group]) == result["totals"][metric]
        empty = client.post(
            "/api/analytics/overview", json={**body, "start": "2027-01-01", "end": "2027-01-07"}, headers=headers
        ).json()
        assert empty["status"] == "no_data" and empty["totals"]["screenings"] is None and empty["daily"] == []


def test_attribution_empty_period_and_invalid_scope_are_explicit():
    with TestClient(application()) as client:
        headers = login(client)
        body = request()
        body["report"]["start"] = "2027-01-01"
        body["report"]["end"] = "2027-01-07"
        response = client.post("/api/analytics/attribution", json=body, headers=headers)
        assert response.status_code == 200 and response.json()["status"] == "not_applicable"
        body = request()
        body["report"]["end"] = "2026-10-15"
        assert client.post("/api/analytics/attribution", json=body, headers=headers).status_code == 422


def test_recorded_zero_is_not_missing_and_http_cannot_select_internal_shortcut():
    settings = Settings(mode="demo")
    rows = [
        {"day": "2026-10-01", "channel": "社区", "age_band": "40–59岁", "screenings": 0, "marked": 0, "followups": 0}
    ]
    write_snapshot(settings.analytics_write_url, rows, "synthetic_demo", date(2026, 10, 21), "zero-record-fixture")
    with TestClient(create_app(settings)) as client:
        headers = login(client)
        result = client.post(
            "/api/analytics/overview", json={"start": "2026-10-01", "end": "2026-10-07"}, headers=headers
        ).json()
        assert result["status"] == "completed" and result["totals"]["screenings"] == 0
        assert result["totals"]["followup_rate"] is None and len(result["daily"]) == 1
        body = {**request()["baseline"], "trusted_template": True}
        assert client.post("/api/analytics/query", json=body, headers=headers).status_code == 422
