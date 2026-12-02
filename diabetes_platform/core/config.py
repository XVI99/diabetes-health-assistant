"""Read settings once; never put an API key in source code."""

# 模块说明：只读取一次配置；严禁把 API 密钥硬编码进源代码。
import os  # 标准库：读取环境变量 os.getenv
from pathlib import Path  # 标准库：面向对象的文件路径操作

from dotenv import load_dotenv  # 第三方库：从 .env 文件加载环境变量

from diabetes_platform.core.config_loader import load_configuration, project_path

# 定位项目根目录：config.py 位于 diabetes_platform/core/ 下，
# resolve() 得到绝对路径后向上退 2 级（core -> diabetes_platform -> 项目根）
ROOT = Path(__file__).resolve().parents[2]


class Settings:  # 应用配置类：集中管理所有可配置项
    def __init__(
        self, mode=None, model_dir=None, *, config_file=None, env_file=None
    ):  # mode 和 model_dir 允许外部注入，None 时走默认值
        # 加载项目根目录下的 .env 文件到进程环境变量；
        # override=False 表示不覆盖系统中已存在的同名环境变量
        # env_file=False is useful for isolated tools/tests; normal startup keeps
        # the existing .env behavior, including library-specific environment flags.
        dotenv_path = (
            None if env_file is False else project_path(ROOT, env_file or ".env")
        )
        if dotenv_path is not None:
            load_dotenv(dotenv_path, override=False, interpolate=False)
        explicit = {}
        if mode is not None:
            explicit["llm"] = {"mode": mode}
        if model_dir is not None:
            explicit["paths"] = {"model_dir": str(model_dir)}
        config, self.config_files = load_configuration(
            ROOT, config_file, environment=os.environ, overrides=explicit
        )
        self.langfuse_enabled = config.observability.enabled
        self.langfuse_base_url = config.observability.base_url
        self.langfuse_public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "")
        self.langfuse_secret_key = os.getenv("LANGFUSE_SECRET_KEY", "")
        if self.langfuse_enabled and not (self.langfuse_public_key and self.langfuse_secret_key):
            raise ValueError("启用Langfuse需要配置项目公钥和密钥")
        self.ingestion_backend = config.ingestion.backend
        self.ingestion_queue = config.ingestion.queue
        self.ingestion_dispatch_interval = config.ingestion.dispatch_interval_seconds
        self.ingestion_broker_url = os.getenv("INGESTION_BROKER_URL", "")
        if self.ingestion_backend == "celery":
            from urllib.parse import urlsplit
            if urlsplit(self.ingestion_broker_url).scheme not in {"redis", "rediss"}:
                raise ValueError("Celery导入模式需要INGESTION_BROKER_URL配置Redis地址")
            if not config.retrieval.qdrant_url:
                raise ValueError("Celery导入模式需要持久化的远程Qdrant，不能使用进程内存索引")
        # Legacy flat attributes remain the application boundary. YAML defaults
        # and typed validation replace the former per-line getenv defaults.
        # LLM 工作模式：优先用传入参数，其次取环境变量 LLM_MODE，兜底为 "demo"
        self.mode = config.llm.mode
        self.llm_max_concurrency = config.llm.max_concurrency
        self.llm_max_waiting = config.llm.max_waiting
        self.llm_queue_timeout = config.llm.queue_timeout_seconds
        # LLM 模型标识：从环境变量 LLM_MODEL 读取，兜底为 openai/qwen3.8-flash
        self.model = config.llm.model
        # LLM 服务地址：默认使用阿里云百炼（DashScope）的 OpenAI 兼容接口
        self.base_url = config.llm.base_url
        # LLM API 密钥：从环境变量读取，默认为空字符串（绝不硬编码进代码）
        self.api_key = os.getenv("LLM_API_KEY", "")
        # 机器学习预测器的模型文件目录：优先用传入参数，否则用项目根下 artifacts/predictor
        self.model_dir = project_path(ROOT, config.paths.model_dir)
        # 知识库文件路径：项目根下 data/knowledge.json
        self.knowledge_file = project_path(ROOT, config.paths.knowledge_file)
        # 演示用每日数据文件路径：项目根下 data/demo_daily.json
        self.demo_file = project_path(ROOT, config.paths.demo_file)
        # 【补齐】个人数据 SQLite 数据库路径：项目根下 artifacts/personal.sqlite（用户/会话/测评/消息全在这）
        self.personal_db = project_path(ROOT, config.paths.personal_db)
        # 【补齐】允许的跨域来源白名单：供 same_origin 依赖做 Origin 校验；逗号分隔；
        # 默认同时放行 5001（后端本机地址）与 5174（Vite 前端开发地址）的 127.0.0.1/localhost 两种写法
        self.allowed_origins = set(config.web.allowed_origins)
        # 【补齐】会话 Cookie 的 Secure 开关：环境变量 COOKIE_SECURE=1 时要求 HTTPS 传输；默认 0 适配本地 HTTP 开发
        self.cookie_secure = config.web.cookie_secure
        # 【补齐】检索升级相关配置（向量/重排/HyDE，配合 requirements-retrieval-extra.txt 使用）：
        # 嵌入模型名：为空表示未启用向量检索；须形如 openai/<model> 走 OpenAI 兼容通道
        self.embedding_model = config.embedding.model
        # 嵌入服务地址：未单独配置时复用 LLM 的 base_url（同厂商一站式开通）
        self.embedding_base_url = config.embedding.base_url or self.base_url
        # 嵌入服务密钥：未单独配置时复用 LLM 密钥
        self.embedding_api_key = os.getenv("EMBEDDING_API_KEY") or self.api_key
        # 可选本地BGE-M3双向量；不填写时继续使用原兼容API或显式词法模式。
        self.embedding_backend = config.embedding.backend
        self.bge_m3_model_dir = (
            project_path(ROOT, config.bge_m3.model_dir).as_posix()
            if config.bge_m3.model_dir
            else ""
        )
        self.bge_m3_device = config.bge_m3.device
        self.bge_m3_revision = config.bge_m3.revision
        self.bge_m3_keep_loaded = config.bge_m3.keep_loaded
        if self.embedding_backend not in {"api", "bge_m3"}:
            raise ValueError("EMBEDDING_BACKEND只能为api或bge_m3")
        # 文字模型不能被假定支持图片；视觉描述使用独立配置且只在live启用。
        self.vision_model = config.vision.model
        self.vision_base_url = config.vision.base_url or self.base_url
        self.vision_api_key = os.getenv("VISION_API_KEY") or self.api_key
        # Qdrant 向量数据库地址：为空表示不使用独立向量库（走本地内联向量）
        self.qdrant_url = config.retrieval.qdrant_url
        # 重排模型名：为空表示不做两阶段精排，仅保留粗排
        self.reranker_model = config.retrieval.reranker_model
        # HyDE（假设性文档嵌入）开关：=1 时先用 LLM 生成假设答案再检索，提高语义召回（增加一次 LLM 调用）
        self.hyde_enabled = config.retrieval.hyde_enabled
        # 【补齐】文档解析服务（MinerU）配置：把 PDF 等文档解析为 Markdown 供知识库入库
        self.mineru_url = config.mineru.url  # MinerU 服务地址：为空表示禁用文档上传解析
        self.mineru_api_key = os.getenv(
            "MINERU_API_KEY", ""
        )  # MinerU 鉴权密钥（不硬编码）
        self.mineru_tier = (
            config.mineru.tier
        )  # 解析档位：默认 standard（另有更快的优先档）
        self.mineru_total_timeout = config.mineru.total_timeout_seconds
        self.pdf_max_pages = config.pdf.max_pages
        self.pdf_max_pixels = config.pdf.max_pixels
        self.pdf_timeout_seconds = config.pdf.timeout_seconds
        self.pdf_memory_mib = config.pdf.memory_mib
        self.pdf_tessdata_dir = project_path(ROOT, config.pdf.tessdata_dir)
        self.pdf_ocr_languages = config.pdf.ocr_languages
        self.upload_dir = project_path(
            ROOT, config.paths.upload_dir
        )  # 上传文档的暂存目录：项目根下 artifacts/knowledge_uploads
        # 【补齐】对象存储（MinIO）配置：存放解析后的知识文档
        self.minio_endpoint = (
            config.minio.endpoint
        )  # MinIO 服务地址：为空表示不启用对象存储
        self.minio_access_key = os.getenv("MINIO_ACCESS_KEY", "")  # MinIO 访问密钥
        self.minio_secret_key = os.getenv(
            "MINIO_SECRET_KEY", ""
        )  # MinIO 秘密密钥（均走环境变量，不入代码）
        self.minio_bucket = config.minio.bucket  # 公共资料桶：默认 public-knowledge
        self.minio_private_bucket = config.minio.private_bucket
        self.minio_legacy_bucket = config.minio.legacy_bucket
        self.private_key_service_url = config.private_files.key_service_url.rstrip("/")
        # 可为个人桶配置单独的存储账号；此账号不持有解密主密钥。
        self.minio_private_access_key = os.getenv("MINIO_PRIVATE_ACCESS_KEY", "")
        self.minio_private_secret_key = os.getenv("MINIO_PRIVATE_SECRET_KEY", "")
        self.minio_secure = (
            config.minio.secure
        )  # 是否走 TLS 连接 MinIO：默认 1（生产 HTTPS），本地可用 MINIO_SECURE=0
        default_analytics = (
            "sqlite:///" + project_path(ROOT, config.paths.analytics_db).as_posix()
        )
        self.analytics_read_url = os.getenv("ANALYTICS_READ_URL") or default_analytics
        self.analytics_write_url = os.getenv("ANALYTICS_WRITE_URL") or default_analytics
        self.elasticsearch_url = config.analytics.elasticsearch_url
        self.elasticsearch_api_key = os.getenv("ELASTICSEARCH_API_KEY", "")
        self.metadata_index = config.analytics.metadata_index
        # 元数据的可对照推理服务；空配置不会启动或冒充TEI。
        self.tei_base_url = config.analytics.tei_base_url
        self.tei_large_url = config.analytics.tei_large_url
        self.kibana_url = config.analytics.kibana_url
        self.neo4j_uri = config.graph.uri
        self.neo4j_user = config.graph.user
        self.neo4j_password = os.getenv("NEO4J_PASSWORD", "")
        self.neo4j_database = config.graph.database
        self.graph_rag_enabled = config.graph.enabled
        if self.graph_rag_enabled and not self.neo4j_uri:
            raise ValueError(
                "开启图谱融合前须配置Neo4j；不使用内存词项共现冒充知识图谱"
            )
        self.extract_model = config.extraction.model
        self.extract_base_url = config.extraction.base_url
        self.extract_api_key = os.getenv("EXTRACT_API_KEY", "")
        self.extract_release_manifest = (
            str(project_path(ROOT, config.extraction.release_manifest))
            if config.extraction.release_manifest
            else ""
        )
        if self.extract_model:
            from urllib.parse import urlsplit

            from diabetes_platform.infrastructure.llm.release import check_release

            endpoint = urlsplit(self.extract_base_url)
            if (
                endpoint.username
                or endpoint.password
                or endpoint.fragment
                or not (
                    endpoint.scheme == "https"
                    or (
                        endpoint.scheme == "http"
                        and endpoint.hostname in {"127.0.0.1", "localhost", "::1"}
                    )
                )
            ):
                raise ValueError(
                    "EXTRACT_BASE_URL must be authorized HTTPS or loopback HTTP"
                )
            if not self.extract_api_key:
                raise ValueError(
                    "The extraction endpoint requires a local configured key"
                )
            check_release(self.extract_release_manifest, self.extract_model)
        self.runtime_redis_url = os.getenv("RUNTIME_REDIS_URL", "")
        self.runtime_prefix = config.runtime.prefix
        # 校验：模式只允许 "demo"（演示，不调用真实 LLM）或 "live"（真实调用）
        if self.mode not in {"demo", "live"}:
            raise ValueError("LLM_MODE只能填写demo或live")
        # 校验：live 模式必须提供 API 密钥，否则无法调用真实 LLM 服务
        if self.mode == "live" and not self.api_key:
            raise ValueError("live模式需要在本机.env中配置LLM_API_KEY")

        # These values are consumed by real LLM/Embedding, RRF, TEI and MCP adapters.
        self.llm_request_timeout = config.llm.request_timeout_seconds
        self.llm_total_timeout = config.llm.total_timeout_seconds
        self.llm_max_tokens = config.llm.max_tokens
        self.llm_extract_max_tokens = config.llm.extract_max_tokens
        self.embedding_request_timeout = config.embedding.request_timeout_seconds
        self.embedding_total_timeout = config.embedding.total_timeout_seconds
        self.embedding_batch_size = config.embedding.batch_size
        self.retrieval_rrf_k = config.retrieval.rrf_k
        self.retrieval_candidate_limit = config.retrieval.candidate_limit
        for name in (
            "route_timeout_seconds",
            "rerank_timeout_seconds",
            "rerank_min_top_k",
            "rerank_max_top_k",
            "rerank_gap_abs",
            "rerank_gap_ratio",
            "rerank_min_score",
            "rerank_batch_size",
            "rerank_max_length",
            "rerank_keep_loaded",
            "context_max_bytes",
            "context_max_tokens",
            "context_window_tokens",
            "context_tokenizer_dir",
        ):
            setattr(self, name, getattr(config.retrieval, name))
        if self.context_tokenizer_dir:
            self.context_tokenizer_dir = project_path(ROOT, self.context_tokenizer_dir).as_posix()
        self.web_search_enabled = config.web_search.enabled
        self.web_search_url = config.web_search.url
        self.web_search_transport = config.web_search.transport
        self.web_search_tool = config.web_search.tool
        self.web_search_timeout = config.web_search.timeout_seconds
        self.web_search_limit = config.web_search.limit
        self.web_search_domains = tuple(config.web_search.allowed_domains)
        self.web_search_api_key = os.getenv("WEB_SEARCH_API_KEY") or self.api_key
        self.tei_timeout = config.analytics.tei_timeout_seconds
        self.tei_batch_size = config.analytics.tei_batch_size
        self.analytics_timeout = config.analytics.workflow_timeout_seconds
        self.analytics_keyword_limit = config.analytics.keyword_limit
        self.analytics_expansion_limit = config.analytics.expansion_limit
        self.log_dir = project_path(ROOT, config.logging.directory)
        self.log_level = config.logging.level
        self.log_rotation = config.logging.rotation
        self.log_retention = config.logging.retention
        self.mcp_api_url = config.mcp.api_url
        self.mcp_request_timeout = config.mcp.request_timeout_seconds
        self.mcp_model_timeout = config.mcp.model_timeout_seconds
