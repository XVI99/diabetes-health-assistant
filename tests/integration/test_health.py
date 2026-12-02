from fastapi.testclient import TestClient

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings

def test_health_returns_ok(tmp_path):
  settings = Settings(mode="demo")
  settings.personal_db = tmp_path / "personal.sqlite"
  with TestClient(create_app(settings)) as client:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "framework": "FastAPI",
    }
