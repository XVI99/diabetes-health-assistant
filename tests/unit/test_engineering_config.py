import pytest

from diabetes_platform.core.config import Settings


@pytest.mark.parametrize(
    "variable,value",
    [
        ("INGESTION_BACKEND", "unsupported"),
        ("INGESTION_QUEUE", "queue with spaces"),
        ("INGESTION_DISPATCH_INTERVAL_SECONDS", "0"),
        ("INGESTION_DISPATCH_INTERVAL_SECONDS", "301"),
    ],
)
def test_invalid_worker_configuration_is_rejected(monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValueError):
        Settings(mode="demo")


def test_celery_requires_broker_and_persistent_qdrant(monkeypatch):
    monkeypatch.setenv("INGESTION_BACKEND", "celery")
    with pytest.raises(ValueError, match="Redis"):
        Settings(mode="demo")
    monkeypatch.setenv("INGESTION_BROKER_URL", "redis://localhost:6379/1")
    with pytest.raises(ValueError, match="Qdrant"):
        Settings(mode="demo")
    monkeypatch.setenv("QDRANT_URL", "http://localhost:6333")
    assert Settings(mode="demo").ingestion_backend == "celery"


def test_tracing_requires_credentials_and_safe_endpoint(monkeypatch):
    monkeypatch.setenv("LANGFUSE_ENABLED", "1")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "")
    with pytest.raises(ValueError, match="密钥"):
        Settings(mode="demo")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "isolated-public-key")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "isolated-secret")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://user:never-echo@example.test/")
    with pytest.raises(ValueError) as error:
        Settings(mode="demo")
    assert "never-echo" not in str(error.value)
