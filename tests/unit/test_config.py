"""Configuration precedence, safe failures, and parameters consumed by adapters."""

import asyncio
import json
import sys
from types import SimpleNamespace

import httpx
import pytest
from omegaconf import OmegaConf

from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.core.config_loader import (
    ENVIRONMENT_FIELDS,
    ConfigurationError,
    load_configuration,
    project_path,
)


def profile(tmp_path, value):
    path = tmp_path / "settings.yaml"
    path.write_text(value, encoding="utf-8")
    return path


def test_yaml_defaults_are_typed_readonly_and_interpolation_follows_final_endpoint():
    config, files = load_configuration(
        ROOT, environment={"LLM_BASE_URL": "https://model.test/v1"}
    )
    assert len(files) == 1
    assert config.llm.mode == "demo"
    assert (
        config.embedding.base_url == config.vision.base_url == "https://model.test/v1"
    )
    assert type(config.llm.max_tokens) is int and type(config.web.cookie_secure) is bool
    assert OmegaConf.is_readonly(config)


def test_yaml_environment_and_explicit_arguments_merge_in_order(tmp_path):
    path = profile(tmp_path, "llm:\n  max_tokens: 1700\n  request_timeout_seconds: 6\n")
    config, files = load_configuration(
        ROOT,
        path,
        environment={"LLM_MAX_TOKENS": "1800"},
        overrides={"llm": {"max_tokens": 1900}},
    )
    assert config.llm.max_tokens == 1900 and config.llm.request_timeout_seconds == 6
    assert len(files) == 2 and files[1] == path


@pytest.mark.parametrize(
    "body",
    [
        "llm:\n  tiemout: 10\n",
        "llm:\n  max_tokens: not-an-integer\n",
        "llm:\n  max_tokens: 0\n",
        "llm:\n  request_timeout_seconds: 60\n  total_timeout_seconds: 20\n",
        "llm:\n  request_timeout_seconds: .nan\n",
        "embedding:\n  batch_size: 0\n",
        "analytics:\n  tei_batch_size: 1000\n",
        "web:\n  cookie_secure: flase\n",
        "llm:\n  base_url: ${does_not_exist}\n",
        "- wrong-root-shape\n",
    ],
)
def test_invalid_config_is_rejected_before_services_start(tmp_path, body):
    with pytest.raises(ConfigurationError):
        load_configuration(ROOT, profile(tmp_path, body), environment={})


@pytest.mark.parametrize("value", ["0", "false", "1", "true"])
def test_legacy_boolean_variables_are_converted_to_real_booleans(value):
    config, _ = load_configuration(ROOT, environment={"COOKIE_SECURE": value})
    assert config.web.cookie_secure is (value in {"1", "true"})


def test_error_messages_do_not_repeat_unknown_secret_values_or_broken_yaml(tmp_path):
    secret = "private-test-value-never-echo"
    for text in (f"llm:\n  api_key: {secret}\n", f"llm: [{secret}\n"):
        with pytest.raises(ConfigurationError) as captured:
            load_configuration(ROOT, profile(tmp_path, text), environment={})
        assert secret not in str(captured.value)
        assert captured.value.__suppress_context__


def test_selected_missing_yaml_does_not_silently_fall_back(tmp_path):
    with pytest.raises(ConfigurationError, match="无法读取YAML"):
        load_configuration(ROOT, tmp_path / "missing.yaml", environment={})


def test_missing_required_default_value_is_rejected(tmp_path):
    config, _ = load_configuration(ROOT, environment={})
    editable = OmegaConf.create(OmegaConf.to_container(config, resolve=False))
    editable.llm.model = "???"
    folder = tmp_path / "config"
    folder.mkdir()
    OmegaConf.save(editable, folder / "settings.yaml")
    with pytest.raises(ConfigurationError, match="llm.model"):
        load_configuration(tmp_path, environment={})


def test_settings_keep_env_secret_literal_and_explicit_constructor_priority(
    tmp_path, monkeypatch
):
    for name in ENVIRONMENT_FIELDS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_MODEL", "system-model")
    path = profile(tmp_path, "llm:\n  model: yaml-model\n  mode: live\n")
    env_file = tmp_path / "private.env"
    secret = "test-only-${literal-password}"
    env_file.write_text(
        f"LLM_MODEL=dotenv-model\nLLM_API_KEY='{secret}'\n", encoding="utf-8"
    )
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    # Track dotenv's environment writes so pytest restores them afterwards.
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.delenv("LLM_API_KEY")
    settings = Settings(
        mode="demo",
        model_dir=tmp_path / "classifier",
        config_file=path,
        env_file=env_file,
    )
    assert settings.mode == "demo" and settings.model == "system-model"
    assert settings.model_dir == tmp_path / "classifier"
    assert settings.api_key == secret
    assert secret not in repr(settings)


def test_relative_paths_are_anchored_to_project_not_terminal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(mode="demo", model_dir="artifacts/predictor", env_file=False)
    assert settings.model_dir == ROOT / "artifacts/predictor"
    assert project_path(ROOT, "config/settings.yaml") == ROOT / "config/settings.yaml"


def test_yaml_parameters_reach_the_actual_llm_gateway(tmp_path, monkeypatch):
    from diabetes_platform.infrastructure.llm.gateway import LLMGateway

    seen = []

    async def completion(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"hypothesis":"检索假设"}')
                )
            ]
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(acompletion=completion))
    path = profile(
        tmp_path,
        "llm:\n  max_tokens: 31\n  request_timeout_seconds: 2\n  total_timeout_seconds: 3\n",
    )
    settings = Settings(mode="live", config_file=path, env_file=False)
    result = asyncio.run(LLMGateway(settings).generate("hyde", "合成检索问题", {}, []))
    assert result["hypothesis"] == "检索假设"
    assert seen[0]["max_tokens"] == 31 and seen[0]["timeout"] == 2


def test_yaml_parameters_reach_vector_batches_and_rrf(tmp_path):
    from diabetes_platform.domain.knowledge.service import ReviewedKnowledge
    from diabetes_platform.infrastructure.retrieval.managed import VectorIndex

    path = profile(
        tmp_path,
        "embedding:\n  batch_size: 2\nretrieval:\n  rrf_k: 1\n  candidate_limit: 1\n",
    )
    settings = Settings(mode="demo", config_file=path, env_file=False)
    batches = []

    class Embedder:
        identity = "config-test"
        enabled = True

        async def embed(self, texts):
            batches.append(len(texts))
            return [[1.0, 0.0] for _ in texts]

    class Reranker:
        async def rank(self, question, candidates):
            return candidates

    chunks = [
        {
            "id": str(index),
            "version": "v1",
            "title": "合成",
            "text": "文字",
            "strategy": "window",
        }
        for index in range(5)
    ]

    async def run():
        index = VectorIndex(settings, Embedder())
        try:
            vectors = await index.embed_chunks(chunks)
            assert len(vectors) == 5 and batches == [2, 2, 1]
        finally:
            await index.close()
        service = ReviewedKnowledge(None, None, Reranker(), None, settings, None)
        result = await service.finish(
            {
                "question": "合成",
                "chunks": chunks,
                "rankings": [[{"id": "0"}, {"id": "1"}]],
            }
        )
        assert len(result["sources"]) == 1 and result["sources"][0]["rrf_score"] == 0.5

    asyncio.run(run())


def test_tei_configured_batch_and_timeout_reach_http_client():
    from diabetes_platform.infrastructure.retrieval.tei import TEIEmbedder

    sizes, timeouts = [], []

    def handler(request):
        if request.url.path == "/info":
            return httpx.Response(200, json={"model_id": "BAAI/bge-base-zh-v1.5"})
        values = json.loads(request.content)["inputs"]
        sizes.append(len(values))
        timeouts.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json=[[1.0] + [0.0] * 767 for _ in values])

    async def run():
        client = TEIEmbedder(
            "http://tei.test",
            "tei_base",
            httpx.MockTransport(handler),
            timeout=7,
            batch_size=2,
        )
        try:
            assert len(await client.embed(["合成"] * 5)) == 5
        finally:
            await client.close()

    asyncio.run(run())
    assert sizes == [2, 2, 1] and timeouts == [7, 7, 7]


def test_mcp_proxy_uses_yaml_endpoint_and_timeouts(tmp_path, monkeypatch):
    from diabetes_platform.infrastructure.mcp.proxy import APIProxy

    path = profile(
        tmp_path,
        "mcp:\n  api_url: http://127.0.0.1:5009\n  request_timeout_seconds: 5\n  model_timeout_seconds: 11\n",
    )
    monkeypatch.setenv("APP_CONFIG_FILE", str(path))
    monkeypatch.delenv("MCP_API_URL", raising=False)
    proxy = APIProxy()
    assert proxy.base == "http://127.0.0.1:5009"
    assert (
        proxy.settings.mcp_request_timeout == 5
        and proxy.settings.mcp_model_timeout == 11
    )
