"""Typed shapes for public YAML settings; credentials stay in the environment."""

from dataclasses import dataclass, field

from omegaconf import MISSING


@dataclass
class LLMConfig:
    mode: str = MISSING
    model: str = MISSING
    base_url: str = MISSING
    request_timeout_seconds: float = MISSING
    total_timeout_seconds: float = MISSING
    max_tokens: int = MISSING
    extract_max_tokens: int = MISSING
    max_concurrency: int = 4
    max_waiting: int = 16
    queue_timeout_seconds: float = 3.0


@dataclass
class PathsConfig:
    model_dir: str = MISSING
    knowledge_file: str = MISSING
    demo_file: str = MISSING
    personal_db: str = MISSING
    upload_dir: str = MISSING
    analytics_db: str = MISSING


@dataclass
class WebConfig:
    allowed_origins: list[str] = MISSING
    cookie_secure: bool = MISSING


@dataclass
class EmbeddingConfig:
    backend: str = MISSING
    model: str = MISSING
    base_url: str = MISSING
    request_timeout_seconds: float = MISSING
    total_timeout_seconds: float = MISSING
    batch_size: int = MISSING


@dataclass
class BgeM3Config:
    model_dir: str = MISSING
    device: str = MISSING
    revision: str = MISSING
    keep_loaded: bool = MISSING


@dataclass
class VisionConfig:
    model: str = MISSING
    base_url: str = MISSING


@dataclass
class RetrievalConfig:
    qdrant_url: str = MISSING
    reranker_model: str = MISSING
    hyde_enabled: bool = MISSING
    rrf_k: int = MISSING
    candidate_limit: int = MISSING
    route_timeout_seconds: float = 60
    rerank_timeout_seconds: float = 60
    rerank_min_top_k: int = 1
    rerank_max_top_k: int = 4
    rerank_gap_abs: float = 0.25
    rerank_gap_ratio: float = 0.5
    rerank_min_score: float = 0.05
    rerank_batch_size: int = 4
    rerank_max_length: int = 512
    rerank_keep_loaded: bool = False
    context_max_bytes: int = 24000
    context_max_tokens: int = 8000
    context_window_tokens: int = 32768
    context_tokenizer_dir: str = ""


@dataclass
class WebSearchConfig:
    enabled: bool = False
    url: str = "https://dashscope.aliyuncs.com/api/v1/mcps/WebSearch/mcp"
    transport: str = "streamable_http"
    tool: str = "bailian_web_search"
    timeout_seconds: float = 20
    limit: int = 5
    allowed_domains: list[str] = field(
        default_factory=lambda: ["niddk.nih.gov", "cdc.gov", "who.int", "nhc.gov.cn"]
    )


@dataclass
class MinerUConfig:
    url: str = MISSING
    tier: str = MISSING
    total_timeout_seconds: float = 120


@dataclass
class PDFConfig:
    max_pages: int = 200
    max_pixels: int = 12000000
    timeout_seconds: float = 90
    memory_mib: int = 768
    tessdata_dir: str = "artifacts/models/tessdata"
    ocr_languages: str = "eng+chi_sim"


@dataclass
class MinIOConfig:
    endpoint: str = MISSING
    bucket: str = MISSING
    secure: bool = MISSING
    private_bucket: str = "private-health-data"
    legacy_bucket: str = "health-knowledge"


@dataclass
class PrivateFilesConfig:
    key_service_url: str = ""


@dataclass
class AnalyticsConfig:
    elasticsearch_url: str = MISSING
    metadata_index: str = MISSING
    tei_base_url: str = MISSING
    tei_large_url: str = MISSING
    kibana_url: str = MISSING
    tei_timeout_seconds: float = MISSING
    tei_batch_size: int = MISSING
    workflow_timeout_seconds: float = 100
    keyword_limit: int = 6
    expansion_limit: int = 2


@dataclass
class LoggingConfig:
    directory: str = "artifacts/logs"
    level: str = "INFO"
    rotation: str = "10 MB"
    retention: str = "7 days"


@dataclass
class GraphConfig:
    uri: str = MISSING
    user: str = MISSING
    database: str = MISSING
    enabled: bool = MISSING


@dataclass
class ExtractionConfig:
    model: str = MISSING
    base_url: str = MISSING
    release_manifest: str = MISSING


@dataclass
class RuntimeConfig:
    prefix: str = MISSING


@dataclass
class MCPConfig:
    api_url: str = MISSING
    request_timeout_seconds: float = MISSING
    model_timeout_seconds: float = MISSING


@dataclass
class ObservabilityConfig:
    enabled: bool = False
    base_url: str = "http://localhost:3000"


@dataclass
class IngestionConfig:
    backend: str = "local"
    queue: str = "diabetes.ingestion"
    dispatch_interval_seconds: int = 15


@dataclass
class ApplicationConfig:
    observability: ObservabilityConfig = field(default_factory=ObservabilityConfig)
    ingestion: IngestionConfig = field(default_factory=IngestionConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    web: WebConfig = field(default_factory=WebConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    bge_m3: BgeM3Config = field(default_factory=BgeM3Config)
    vision: VisionConfig = field(default_factory=VisionConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    mineru: MinerUConfig = field(default_factory=MinerUConfig)
    minio: MinIOConfig = field(default_factory=MinIOConfig)
    analytics: AnalyticsConfig = field(default_factory=AnalyticsConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    graph: GraphConfig = field(default_factory=GraphConfig)
    extraction: ExtractionConfig = field(default_factory=ExtractionConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    mcp: MCPConfig = field(default_factory=MCPConfig)
    web_search: WebSearchConfig = field(default_factory=WebSearchConfig)
    private_files: PrivateFilesConfig = field(default_factory=PrivateFilesConfig)
    pdf: PDFConfig = field(default_factory=PDFConfig)
