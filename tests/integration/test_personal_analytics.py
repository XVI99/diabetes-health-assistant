"""Personal analytics uses real saved predictions and never the business snapshot."""

import json
from datetime import date
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.personal.analysis_planning import plan_question
from diabetes_platform.infrastructure.database.models import assessments
from diabetes_platform.infrastructure.database.personal_analytics import (
    validate_personal_sql,
)

WRITE = {"X-Requested-With": "diabetes-ui"}


def login(client, name):
    body = {"username": name, "password": "personal-analytics-test-password"}
    client.post("/api/auth/register", json=body, headers=WRITE)
    response = client.post("/api/auth/login", json=body, headers=WRITE)
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}, client.get(
        "/api/auth/me"
    ).json()["id"]


@pytest.fixture
def sample_app():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        headers, uid = login(client, "personal_alice")
        services = client.app.state.services
        features = json.loads(
            (ROOT / "examples/assessment.json").read_text(encoding="utf-8")
        )["features"]

        def save(stamp, bmi, *, owner=uid, version=None, schema=None, mutate=None):
            prediction = services.predictor.predict({**features, "BMI": bmi})
            if version:
                prediction["model_version"] = version
            if schema:
                prediction["schema_version"] = schema
            if mutate:
                mutate(prediction)
            identifier = str(uuid4())
            with services.store.engine.begin() as connection:
                connection.execute(
                    insert(assessments).values(
                        id=identifier,
                        user_id=owner,
                        created_at=stamp,
                        result={"prediction": prediction},
                    )
                )
            return identifier

        yield client, headers, uid, services, save


def query(client, headers, **overrides):
    plan = {
        "start": "2026-09-01",
        "end": "2026-10-28",
        "metric": "BMI",
        "action": "trend",
        **overrides,
    }
    return client.post("/api/me/analytics/query", json={"plan": plan}, headers=headers)


def test_owner_scoped_full_range_trend_and_category_semantics(sample_app):
    client, headers, uid, _services, save = sample_app
    for index in range(25):
        save(f"2026-10-{index + 1:02d}T00:00:00+00:00", 20 + index)
    _, bob = login(client, "personal_bob")
    save("2026-10-01T00:00:00+00:00", 99, owner=bob)
    headers, _ = login(client, "personal_alice")
    result = query(client, headers, group_by="week").json()
    assert result["record_count"] == 25  # Not the old 20-row browser page.
    assert result["groups"][0]["mean"] == 32
    assert result["groups"][0]["max"] == 44
    assert len(result["trend"]) == 4
    assert result["processing"]["external_calls"] is False
    assert uid not in json.dumps(result)
    assert all("user_id = ?" in sql for sql in result["query_policy"]["sql_template"])
    category = query(client, headers, metric="Age").json()
    assert "mean" not in category["groups"][0]
    assert category["groups"][0]["distribution"][0]["label"] == "45–49岁"
    assert category["groups"][0]["distribution"][0]["ratio"] == 1
    records = query(client, headers, action="records", limit=10, offset=20).json()
    assert len(records["records"]) == 5
    assert records["pagination"]["total"] == 25


def test_shanghai_boundary_missing_days_and_period_comparison(sample_app):
    client, headers, _, _, save = sample_app
    save("2026-09-30T15:59:59+00:00", 20)
    save("2026-09-30T16:00:00+00:00", 30)
    save("2026-10-02T16:00:00+00:00", 40)
    result = query(client, headers, start="2026-10-01", end="2026-10-03").json()
    assert result["record_count"] == 2
    assert [item["period"] for item in result["trend"]] == ["2026-10-01", "2026-10-03"]
    compared = query(
        client,
        headers,
        action="compare",
        start="2026-10-01",
        end="2026-10-03",
        baseline_start="2026-09-01",
        baseline_end="2026-09-30",
    ).json()
    assert compared["comparison"]["items"][0]["delta"] == 15
    assert "报告期35.0000" in compared["summary"]


def test_versions_excluded_records_and_no_silent_model_recomputation(sample_app):
    client, headers, _, _, save = sample_app
    save("2026-10-01T00:00:00+00:00", 20)
    save("2026-10-02T00:00:00+00:00", 30, version="historical-model")
    save("2026-10-03T00:00:00+00:00", 40, schema="old-questionnaire")
    save("2026-10-04T00:00:00+00:00", 40, mutate=lambda p: p.update(score=True))
    result = query(
        client, headers, metric="score", action="compare", explain=True
    ).json()
    assert result["record_count"] == 2 and result["excluded_count"] == 2
    assert len(result["groups"]) == 2
    assert result["comparison"]["score_delta"] is None
    assert result["explanation"]["status"] == "unavailable"
    assert result["warnings"]


def test_current_model_contributions_reconcile_and_wrong_saved_scores_refuse(
    sample_app,
):
    client, headers, _, _, save = sample_app
    a = save("2026-10-01T00:00:00+00:00", 20)
    b = save("2026-10-02T00:00:00+00:00", 35)
    result = query(
        client,
        headers,
        action="compare",
        metric="score",
        record_ids=[a, b],
        explain=True,
    ).json()
    explanation = result["explanation"]
    assert explanation["status"] == "available", result
    assert explanation["items"][0]["field"] == "BMI"
    assert explanation["contribution_sum"] == pytest.approx(
        result["comparison"]["score_delta"], abs=1e-10
    )
    assert abs(explanation["residual"]) < 1e-10
    assert (
        explanation
        == query(
            client,
            headers,
            action="compare",
            metric="score",
            record_ids=[a, b],
            explain=True,
        ).json()["explanation"]
    )
    save("2026-10-03T00:00:00+00:00", 36, mutate=lambda p: p.update(score=0.99999))
    invalid = query(
        client, headers, action="compare", metric="score", explain=True
    ).json()
    assert invalid["explanation"]["status"] == "unavailable"
    assert "保存分数不一致" in invalid["explanation"]["message"]


def test_auth_csrf_owner_injection_and_foreign_ids(sample_app):
    client, headers, _, _, save = sample_app
    own = save("2026-10-01T00:00:00+00:00", 20)
    _, bob = login(client, "personal_bob")
    foreign = save("2026-10-02T00:00:00+00:00", 40, owner=bob)
    headers, _ = login(client, "personal_alice")
    assert (
        query(client, headers, action="compare", record_ids=[own, foreign]).status_code
        == 404
    )
    assert query(client, WRITE).status_code == 403
    assert query(client, headers, user_id=bob).status_code == 422
    assert (
        client.post(
            "/api/me/analytics/query",
            json={"question": "最近30天测评记录", "user_id": bob},
            headers=headers,
        ).status_code
        == 422
    )
    client.cookies.clear()
    assert client.get("/api/me/analytics/catalog").status_code == 401


def test_empty_range_and_invalid_plan_are_explicit(sample_app):
    client, headers, *_ = sample_app
    empty = query(client, headers).json()
    assert empty["status"] == "empty" and empty["groups"] == []
    assert query(client, headers, start="2024-01-01").status_code == 422
    assert query(client, headers, end="2026-08-01").status_code == 422
    assert query(client, headers, metric="blood_glucose").status_code == 422
    assert (
        query(
            client,
            headers,
            action="compare",
            baseline_start="2026-10-01",
            baseline_end="2026-10-28",
        ).status_code
        == 422
    )


def test_more_than_budget_is_not_silently_truncated(sample_app, monkeypatch):
    client, headers, _, _, save = sample_app
    save("2026-10-01T00:00:00+00:00", 20)
    save("2026-10-02T00:00:00+00:00", 21)
    monkeypatch.setattr(
        "diabetes_platform.infrastructure.database.personal_analytics.MAX_RECORDS", 1
    )
    assert query(client, headers).status_code == 413


def test_natural_query_runs_without_model_or_business_analytics(
    sample_app, monkeypatch
):
    client, headers, _, services, save = sample_app
    save("2026-10-01T00:00:00+00:00", 20)

    async def forbidden(*args, **kwargs):
        raise AssertionError("Personal query must not call cloud or analyst agent")

    monkeypatch.setattr(services.gateway, "generate", forbidden)
    monkeypatch.setattr(services.data_agent, "run", forbidden)
    result = client.post(
        "/api/me/analytics/query",
        json={"question": "2026-10-01至2026-10-28的BMI趋势，按周统计"},
        headers=headers,
    )
    assert result.status_code == 200 and result.json()["record_count"] == 1
    assert result.json()["plan"]["group_by"] == "week"
    ambiguous = client.post(
        "/api/me/analytics/query", json={"question": "我的情况如何"}, headers=headers
    ).json()
    assert ambiguous["status"] == "needs_clarification"


@pytest.mark.parametrize(
    "text,action,metric",
    [
        ("最近30天的测评记录", "records", "score"),
        ("最近一个月BMI趋势，按周统计", "trend", "BMI"),
        ("本月和上月的模型分数对比", "compare", "score"),
        ("为什么最近两次测评分数变了？", "compare", "score"),
        ("最近7天高血压记录", "summary", "HighBP"),
    ],
)
def test_local_question_planner(text, action, metric):
    result = plan_question(text, date(2026, 10, 29))
    assert result["status"] == "planned", result
    assert result["plan"]["action"] == action
    assert result["plan"]["metric"] == metric


@pytest.mark.parametrize(
    "text",
    [
        "查询所有用户最近30天的BMI",
        "最近30天血糖趋势",
        "最近30天BMI和模型分数",
        "2026-02-30至2026-03-01测评记录",
        "删除我的记录",
        "最近400天的测评记录",
    ],
)
def test_unsupported_questions_clarify_instead_of_executing(text):
    assert plan_question(text, date(2026, 10, 29))["status"] == "needs_clarification"


def test_sql_policy_rejects_owner_removal_union_and_mutation():
    expected = (
        "SELECT id FROM assessments WHERE user_id = ? AND created_at >= ? LIMIT ?"
    )
    validate_personal_sql(expected, expected)
    for sql in [
        "SELECT id FROM assessments",
        expected + "; DELETE FROM assessments",
        expected + " UNION SELECT id FROM users",
        expected.replace("user_id = ?", "1 = 1"),
    ]:
        with pytest.raises(AppError):
            validate_personal_sql(sql, expected)


def test_malformed_prediction_objects_are_excluded_not_500(sample_app):
    client, headers, uid, services, _ = sample_app
    with services.store.engine.begin() as connection:
        connection.execute(
            insert(assessments).values(
                id=str(uuid4()),
                user_id=uid,
                created_at="2026-10-01T00:00:00+00:00",
                result={"prediction": ["broken"]},
            )
        )
    result = query(client, headers).json()
    assert result["excluded_count"] == 1 and result["record_count"] == 0


def test_contributions_with_multiple_feature_changes_and_identical_endpoints(
    sample_app,
):
    _client, _headers, _, services, _ = sample_app
    features = json.loads(
        (ROOT / "examples/assessment.json").read_text(encoding="utf-8")
    )["features"]
    before = services.predictor.predict(features)
    after = services.predictor.predict(
        {**features, "BMI": 35, "HighBP": 0, "PhysActivity": 1, "MentHlth": 0}
    )
    contribution = services.predictor.explain_change(before, after)
    assert contribution["status"] == "available"
    assert len(contribution["items"]) == 4
    assert contribution["evaluated_samples"] == 258
    assert contribution["contribution_sum"] == pytest.approx(
        after["score"] - before["score"], abs=1e-10
    )
    unchanged = services.predictor.explain_change(before, before)
    assert unchanged["items"] == [] and unchanged["score_delta"] == 0


@pytest.mark.parametrize(
    "text",
    [
        "最近30天BMI大于25的记录",
        "最近30天心理不适天数累计多少天",
        "最近三次BMI对比",
        "修改本月BMI为20",
    ],
)
def test_unimplemented_filters_and_write_intents_are_not_silently_ignored(text):
    assert plan_question(text, date(2026, 10, 29))["status"] == "needs_clarification"
