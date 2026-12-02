"""Merge public configuration with OmegaConf and validate it before startup."""

import math
import os
from collections.abc import Mapping
from pathlib import Path

from omegaconf import DictConfig, OmegaConf
from omegaconf.errors import OmegaConfBaseException
from yaml import YAMLError

from diabetes_platform.core.config_schema import ApplicationConfig

# Existing deployments keep their variable names. Secrets are deliberately
# absent: Settings reads them directly, so YAML cannot introduce secret fields.
ENVIRONMENT_FIELDS = {
    "LLM_MAX_CONCURRENCY": "llm.max_concurrency",
    "LLM_MAX_WAITING": "llm.max_waiting",
    "LLM_QUEUE_TIMEOUT_SECONDS": "llm.queue_timeout_seconds",
    "LANGFUSE_ENABLED": "observability.enabled",
    "LANGFUSE_BASE_URL": "observability.base_url",
    "INGESTION_BACKEND": "ingestion.backend",
    "INGESTION_QUEUE": "ingestion.queue",
    "INGESTION_DISPATCH_INTERVAL_SECONDS": "ingestion.dispatch_interval_seconds",
    "LLM_MODE": "llm.mode",
    "LLM_MODEL": "llm.model",
    "LLM_BASE_URL": "llm.base_url",
    "LLM_REQUEST_TIMEOUT_SECONDS": "llm.request_timeout_seconds",
    "LLM_TOTAL_TIMEOUT_SECONDS": "llm.total_timeout_seconds",
    "LLM_MAX_TOKENS": "llm.max_tokens",
    "LLM_EXTRACT_MAX_TOKENS": "llm.extract_max_tokens",
    "PREDICTOR_MODEL_DIR": "paths.model_dir",
    "KNOWLEDGE_FILE": "paths.knowledge_file",
    "DEMO_FILE": "paths.demo_file",
    "PERSONAL_DB": "paths.personal_db",
    "UPLOAD_DIR": "paths.upload_dir",
    "ANALYTICS_DB": "paths.analytics_db",
    "APP_ALLOWED_ORIGINS": "web.allowed_origins",
    "COOKIE_SECURE": "web.cookie_secure",
    "EMBEDDING_BACKEND": "embedding.backend",
    "EMBEDDING_MODEL": "embedding.model",
    "EMBEDDING_BASE_URL": "embedding.base_url",
    "EMBEDDING_REQUEST_TIMEOUT_SECONDS": "embedding.request_timeout_seconds",
    "EMBEDDING_TOTAL_TIMEOUT_SECONDS": "embedding.total_timeout_seconds",
    "EMBEDDING_BATCH_SIZE": "embedding.batch_size",
    "BGE_M3_MODEL_DIR": "bge_m3.model_dir",
    "BGE_M3_DEVICE": "bge_m3.device",
    "BGE_M3_REVISION": "bge_m3.revision",
    "BGE_M3_KEEP_LOADED": "bge_m3.keep_loaded",
    "VISION_MODEL": "vision.model",
    "VISION_BASE_URL": "vision.base_url",
    "QDRANT_URL": "retrieval.qdrant_url",
    "RERANKER_MODEL": "retrieval.reranker_model",
    "HYDE_ENABLED": "retrieval.hyde_enabled",
    "RRF_K": "retrieval.rrf_k",
    "RETRIEVAL_CANDIDATE_LIMIT": "retrieval.candidate_limit",
    "RETRIEVAL_ROUTE_TIMEOUT_SECONDS": "retrieval.route_timeout_seconds",
    "RERANK_TIMEOUT_SECONDS": "retrieval.rerank_timeout_seconds",
    "RERANK_MIN_TOP_K": "retrieval.rerank_min_top_k",
    "RERANK_MAX_TOP_K": "retrieval.rerank_max_top_k",
    "RERANK_MIN_SCORE": "retrieval.rerank_min_score",
    "RERANK_KEEP_LOADED": "retrieval.rerank_keep_loaded",
    "QA_CONTEXT_MAX_BYTES": "retrieval.context_max_bytes",
    "QA_CONTEXT_MAX_TOKENS": "retrieval.context_max_tokens",
    "QA_CONTEXT_WINDOW_TOKENS": "retrieval.context_window_tokens",
    "QA_CONTEXT_TOKENIZER_DIR": "retrieval.context_tokenizer_dir",
    "WEB_SEARCH_ENABLED": "web_search.enabled",
    "WEB_SEARCH_MCP_URL": "web_search.url",
    "WEB_SEARCH_TRANSPORT": "web_search.transport",
    "WEB_SEARCH_TOOL": "web_search.tool",
    "MINERU_URL": "mineru.url",
    "MINERU_TIER": "mineru.tier",
    "MINERU_TOTAL_TIMEOUT_SECONDS": "mineru.total_timeout_seconds",
    "PDF_MAX_PAGES": "pdf.max_pages",
    "PDF_MAX_PIXELS": "pdf.max_pixels",
    "PDF_TIMEOUT_SECONDS": "pdf.timeout_seconds",
    "PDF_MEMORY_MIB": "pdf.memory_mib",
    "PDF_TESSDATA_DIR": "pdf.tessdata_dir",
    "PDF_OCR_LANGUAGES": "pdf.ocr_languages",
    "MINIO_ENDPOINT": "minio.endpoint",
    "MINIO_BUCKET": "minio.bucket",
    "MINIO_PRIVATE_BUCKET": "minio.private_bucket",
    "MINIO_LEGACY_BUCKET": "minio.legacy_bucket",
    "PRIVATE_KEY_SERVICE_URL": "private_files.key_service_url",
    "MINIO_SECURE": "minio.secure",
    "ELASTICSEARCH_URL": "analytics.elasticsearch_url",
    "METADATA_INDEX": "analytics.metadata_index",
    "TEI_BASE_URL": "analytics.tei_base_url",
    "TEI_LARGE_URL": "analytics.tei_large_url",
    "KIBANA_URL": "analytics.kibana_url",
    "TEI_TIMEOUT_SECONDS": "analytics.tei_timeout_seconds",
    "TEI_BATCH_SIZE": "analytics.tei_batch_size",
    "ANALYTICS_WORKFLOW_TIMEOUT_SECONDS": "analytics.workflow_timeout_seconds",
    "ANALYTICS_KEYWORD_LIMIT": "analytics.keyword_limit",
    "ANALYTICS_EXPANSION_LIMIT": "analytics.expansion_limit",
    "APP_LOG_DIR": "logging.directory",
    "APP_LOG_LEVEL": "logging.level",
    "NEO4J_URI": "graph.uri",
    "NEO4J_USER": "graph.user",
    "NEO4J_DATABASE": "graph.database",
    "GRAPH_RAG_ENABLED": "graph.enabled",
    "EXTRACT_MODEL": "extraction.model",
    "EXTRACT_BASE_URL": "extraction.base_url",
    "EXTRACT_RELEASE_MANIFEST": "extraction.release_manifest",
    "RUNTIME_PREFIX": "runtime.prefix",
    "MCP_API_URL": "mcp.api_url",
    "MCP_REQUEST_TIMEOUT_SECONDS": "mcp.request_timeout_seconds",
    "MCP_MODEL_TIMEOUT_SECONDS": "mcp.model_timeout_seconds",
}


class ConfigurationError(ValueError):
    """A public error containing a field name, never an input value."""


def project_path(root: Path, value: str | Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else root / path).resolve()


def _load_yaml(path: Path) -> DictConfig:
    try:
        config = OmegaConf.load(path)
    except (OSError, UnicodeError, YAMLError):
        raise ConfigurationError(
            "无法读取YAML配置，请检查文件是否存在、编码和语法"
        ) from None
    if not isinstance(config, DictConfig):
        raise ConfigurationError("YAML配置的最外层必须是字段映射")
    return config


def _validate(config: DictConfig) -> None:
    import re
    from urllib.parse import urlsplit

    if config.ingestion.backend not in {"local", "celery"}:
        raise ConfigurationError("ingestion.backend只能为local或celery")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", config.ingestion.queue):
        raise ConfigurationError("ingestion.queue必须是有效队列名称")
    if not 1 <= config.ingestion.dispatch_interval_seconds <= 300:
        raise ConfigurationError("ingestion.dispatch_interval_seconds必须在1至300之间")
    endpoint = urlsplit(config.observability.base_url)
    if config.observability.enabled and (
        not endpoint.hostname or endpoint.username or endpoint.password
        or endpoint.query or endpoint.fragment or endpoint.path not in {"", "/"}
        or not (endpoint.scheme == "https" or (
            endpoint.scheme == "http" and endpoint.hostname in {"localhost", "127.0.0.1", "::1"}
        ))
    ):
        raise ConfigurationError("Langfuse须配置HTTPS或本机HTTP根地址")

    buckets = (config.minio.bucket, config.minio.private_bucket)
    if (
        buckets[0] == buckets[1]
        or any(
            not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", name)
            for name in buckets
        )
        or config.minio.legacy_bucket == config.minio.private_bucket
    ):
        raise ConfigurationError("公共桶与个人桶须使用不同的有效桶名")
    if config.private_files.key_service_url:
        parsed = urlsplit(config.private_files.key_service_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or (
                parsed.scheme == "http"
                and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            )
        ):
            raise ConfigurationError("密钥服务须使用HTTPS；仅本机开发允许回环HTTP地址")
    ranges = {
        "llm.max_concurrency": (1, 128),
        "llm.max_waiting": (0, 1024),
        "pdf.max_pages": (1, 1000),
        "pdf.max_pixels": (100000, 40000000),
        "pdf.memory_mib": (128, 2048),
        "llm.max_tokens": (1, 32768),
        "llm.extract_max_tokens": (1, 8192),
        "embedding.batch_size": (1, 128),
        "retrieval.rrf_k": (1, 1000),
        "retrieval.candidate_limit": (1, 100),
        "retrieval.rerank_min_top_k": (1, 10),
        "retrieval.rerank_max_top_k": (1, 10),
        "retrieval.rerank_batch_size": (1, 16),
        "retrieval.rerank_max_length": (32, 512),
        "retrieval.context_max_bytes": (4000, 200000),
        "retrieval.context_max_tokens": (128, 131072),
        "retrieval.context_window_tokens": (256, 262144),
        "web_search.limit": (1, 10),
        "analytics.tei_batch_size": (1, 32),
        "analytics.keyword_limit": (1, 12),
        "analytics.expansion_limit": (0, 3),
    }
    for name, (minimum, maximum) in ranges.items():
        value = OmegaConf.select(config, name)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ConfigurationError(f"配置项{name}必须是{minimum}至{maximum}的整数")
    for name in (
        "llm.request_timeout_seconds",
        "llm.total_timeout_seconds",
        "llm.queue_timeout_seconds",
        "embedding.request_timeout_seconds",
        "embedding.total_timeout_seconds",
        "analytics.tei_timeout_seconds",
        "analytics.workflow_timeout_seconds",
        "mcp.request_timeout_seconds",
        "mcp.model_timeout_seconds",
        "retrieval.route_timeout_seconds",
        "retrieval.rerank_timeout_seconds",
        "web_search.timeout_seconds",
        "mineru.total_timeout_seconds",
        "pdf.timeout_seconds",
    ):
        value = OmegaConf.select(config, name)
        if not math.isfinite(value) or not 0 < value <= 600:
            raise ConfigurationError(f"配置项{name}必须大于0且不超过600秒")
    for section in (config.llm, config.embedding):
        if section.total_timeout_seconds < section.request_timeout_seconds:
            raise ConfigurationError("总超时不能小于单次请求超时")
    if config.llm.queue_timeout_seconds > 60:
        raise ConfigurationError("llm.queue_timeout_seconds不能超过60秒")
    if config.retrieval.context_window_tokens <= config.llm.max_tokens:
        raise ConfigurationError("模型上下文窗口必须大于预留的输出Token上限")
    if config.mcp.model_timeout_seconds < config.mcp.request_timeout_seconds:
        raise ConfigurationError("MCP模型等待时间不能小于普通请求超时")
    if config.retrieval.rerank_min_top_k > config.retrieval.rerank_max_top_k:
        raise ConfigurationError("重排最少保留数不能超过最多保留数")
    for name in ("rerank_gap_abs", "rerank_gap_ratio", "rerank_min_score"):
        value = getattr(config.retrieval, name)
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ConfigurationError("重排阈值必须为0至1的有限数值")
    if config.web_search.transport not in {"streamable_http", "sse"}:
        raise ConfigurationError("web_search.transport只能使用streamable_http或sse")
    if not config.web_search.allowed_domains or any(
        not value or "/" in value or ":" in value or " " in value
        for value in config.web_search.allowed_domains
    ):
        raise ConfigurationError("联网搜索必须配置有效的来源域名")
    if any(not value.strip() for value in config.paths.values()):
        raise ConfigurationError("paths中的文件或目录配置不能为空")
    if config.logging.level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigurationError("logging.level不合法")
    if any(not value.strip() for value in config.web.allowed_origins):
        raise ConfigurationError("web.allowed_origins不能包含空来源")


def load_configuration(
    root: Path,
    config_file: str | Path | None = None,
    *,
    environment: Mapping[str, str] | None = None,
    overrides: Mapping | None = None,
) -> tuple[DictConfig, tuple[Path, ...]]:
    """Defaults < optional YAML < effective environment < explicit arguments."""
    environment = os.environ if environment is None else environment
    files = [root / "config/settings.yaml"]
    selected = (
        config_file if config_file is not None else environment.get("APP_CONFIG_FILE")
    )
    if selected:
        files.append(project_path(root, selected))
    try:
        config = OmegaConf.merge(
            OmegaConf.structured(ApplicationConfig),
            *(_load_yaml(path) for path in files),
        )
        for variable, name in ENVIRONMENT_FIELDS.items():
            if variable in environment:
                value = environment[variable]
                if variable == "APP_ALLOWED_ORIGINS":
                    value = [item.strip() for item in value.split(",") if item.strip()]
                OmegaConf.update(config, name, value, merge=False)
        if overrides:
            config = OmegaConf.merge(config, overrides)
        # Resolve only after every layer is merged; references follow the final
        # model endpoint. to_object also checks mandatory values and their types.
        OmegaConf.to_object(config)
        _validate(config)
        OmegaConf.set_readonly(config, True)
        return config, tuple(files)
    except OmegaConfBaseException as error:
        name = getattr(error, "full_key", None) or "未知字段"
        raise ConfigurationError(f"配置字段、类型或变量引用不合法：{name}") from None
