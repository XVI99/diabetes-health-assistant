# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Tests never consume a developer's model credentials or private learning database."""

import pytest

from diabetes_platform.core.config import Settings


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_CONFIG_FILE", "")
    monkeypatch.setenv("LLM_MODE", "demo")
    monkeypatch.setenv("EMBEDDING_BACKEND", "api")
    monkeypatch.setenv("VISION_MODEL", "")
    monkeypatch.setenv("BGE_M3_MODEL_DIR", "")
    monkeypatch.setenv("LLM_API_KEY", "isolated-test-not-a-real-key")
    for key in (
        "EMBEDDING_MODEL",
        "MINIO_ENDPOINT",
        "RERANKER_MODEL",
        "MINERU_URL",
        "QDRANT_URL",
        "ELASTICSEARCH_URL",
        "RUNTIME_REDIS_URL",
        "TEI_BASE_URL",
        "TEI_LARGE_URL",
        "KIBANA_URL",
        "PRIVATE_KEY_SERVICE_URL",
    ):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("EXTRACT_MODEL", "")
    monkeypatch.setenv("HYDE_ENABLED", "0")
    monkeypatch.setenv("WEB_SEARCH_ENABLED", "0")
    monkeypatch.setenv("GRAPH_RAG_ENABLED", "0")
    monkeypatch.setenv("LANGFUSE_ENABLED", "0")
    monkeypatch.setenv("INGESTION_BACKEND", "local")
    monkeypatch.setenv("INGESTION_BROKER_URL", "")
    original = Settings.__init__

    def initialize(self, *args, **kwargs):
        # Application tests never load a developer's private .env or YAML profile.
        # Configuration tests may pass an explicit temporary env_file instead.
        kwargs.setdefault("env_file", False)
        original(self, *args, **kwargs)
        self.personal_db = tmp_path / "personal.sqlite"
        self.upload_dir = tmp_path / "uploads"
        self.log_dir = tmp_path / "logs"
        self.analytics_read_url = (
            "sqlite:///" + (tmp_path / "analytics.sqlite").as_posix()
        )
        self.analytics_write_url = self.analytics_read_url

    monkeypatch.setattr(Settings, "__init__", initialize)
