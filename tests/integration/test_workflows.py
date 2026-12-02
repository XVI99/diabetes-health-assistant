# 第1阶段实现；对应讲解见 doc/01 阶段教程。
import json

import pytest
from fastapi.testclient import TestClient

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.core.errors import ModelUnavailable


def sample():
    return json.loads(
        (ROOT / "examples" / "assessment.json").read_text(encoding="utf-8")
    )


class ControlledGateway:
    async def generate(self, task, question, context, sources):
        return {
            "summary": "受控测试文本，不代表真实模型。",
            "recommendations": ["测试建议"],
            "follow_up": ["测试问题"],
            "citations": [sources[0]["id"]],
        }


class FailedGateway:
    async def generate(self, task, question, context, sources):
        raise ModelUnavailable("受控模拟模型失败")


def test_real_classifier_demo_and_input_contract():
    with TestClient(create_app(settings=Settings(mode="demo"))) as client:
        assert len(client.get("/api/assessment/schema").json()["fields"]) == 16
        response = client.post("/api/assessment", json=sample())
        assert response.status_code == 200, response.text
        result = response.json()
        assert 0 <= result["prediction"]["score"] <= 1
        assert result["prediction"]["features"]["BMI"] == 23.75
        assert result["advice"]["status"] == "unavailable"
        for invalid in ("23.75", True, -1, 101):
            body = sample()
            body["features"]["BMI"] = invalid
            assert client.post("/api/assessment", json=body).status_code == 422
        body = sample()
        body["confirmed"] = False
        assert client.post("/api/assessment", json=body).status_code == 422
        body = sample()
        body["score"] = 0.99
        assert client.post("/api/assessment", json=body).status_code == 422
        body = sample()
        del body["features"]["Income"]
        assert client.post("/api/assessment", json=body).status_code == 422


@pytest.mark.parametrize(
    "gateway,expected",
    [(ControlledGateway(), "available"), (FailedGateway(), "unavailable")],
)
def test_advice_structure_and_failure_retains_prediction(gateway, expected):
    with TestClient(
        create_app(settings=Settings(mode="demo"), gateway=gateway)
    ) as client:
        body = sample()
        body["model_consent"] = {
            "accepted": True,
            "notice_id": client.get("/api/qa/disclosure").json()["notice_id"],
            "scopes": ["question", "assessment"],
        }
        result = client.post("/api/assessment", json=body).json()
        assert result["advice"]["status"] == expected
        assert 0 <= result["prediction"]["score"] <= 1
        if expected == "available":
            assert result["advice"]["evidence"]


def test_missing_model_does_not_break_questionnaire_and_knowledge(tmp_path):
    with TestClient(
        create_app(settings=Settings(mode="demo", model_dir=tmp_path))
    ) as client:
        assert client.get("/api/status").json()["predictor_ready"] is False
        assert client.post("/api/assessment", json=sample()).status_code == 503
        answer = client.post(
            "/api/qa", json={"question": "BMI和心理不适天数如何填写？"}
        ).json()
        assert answer["status"] == "demo_excerpt"
        assert answer["evidence"]


def test_dashboard_reconciliation_empty_and_date_validation():
    with TestClient(create_app(settings=Settings(mode="demo"))) as client:
        result = client.get("/api/dashboard?start=2026-10-02&end=2026-10-03").json()
        assert len(result["daily"]) == 2
        for name in ("daily", "channels", "ages"):
            assert (
                sum(row["screenings"] for row in result[name])
                == result["totals"]["screenings"]
            )
        totals = result["totals"]
        assert totals["followup_rate"] == pytest.approx(
            totals["followups"] / totals["marked"]
        )
        assert result["source"] == "synthetic_demo"
        empty = client.get("/api/dashboard?start=2027-01-01&end=2027-01-02").json()
        assert empty["daily"] == []
        assert empty["totals"]["followup_rate"] is None
        assert client.get("/api/dashboard?start=2026-10-02").status_code == 422
        assert (
            client.get("/api/dashboard?start=2026-10-03&end=2026-10-02").status_code
            == 422
        )
