import copy
import json

import pytest
from fastapi.testclient import TestClient

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings


def request_body():
    example = json.loads(
        (ROOT / "examples/assessment.json").read_text(encoding="utf-8")
    )
    return {key: example[key] for key in ("features", "confirmed")}


def test_prediction_is_real_and_does_not_invoke_retrieval_or_llm(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError(
            "Prediction-only requests must not perform retrieval or LLM calls"
        )

    with TestClient(create_app(Settings(mode="demo"))) as client:
        services = client.app.state.services
        monkeypatch.setattr(services.knowledge, "retrieve", forbidden)
        monkeypatch.setattr(services.gateway, "generate", forbidden)
        body = request_body()
        result = client.post("/api/prediction", json=body)
        assert result.status_code == 200
        expected = services.predictor.predict(body["features"])
        assert result.json()["prediction"] == expected
        assert len(result.json()["questionnaire"]) == 16
        assert "advice" not in result.json()


@pytest.mark.parametrize(
    "kind", ["missing", "boolean", "range", "string", "not_confirmed", "extra"]
)
def test_prediction_reuses_strict_questionnaire_validation(kind):
    body = copy.deepcopy(request_body())
    if kind == "missing":
        del body["features"]["Age"]
    elif kind == "boolean":
        body["features"]["Age"] = True
    elif kind == "range":
        body["features"]["MentHlth"] = 31
    elif kind == "string":
        body["features"]["BMI"] = "23.5"
    elif kind == "not_confirmed":
        body["confirmed"] = False
    else:
        body["question"] = "The prediction-only endpoint does not generate advice"
    with TestClient(create_app(Settings(mode="demo"))) as client:
        assert client.post("/api/prediction", json=body).status_code == 422
