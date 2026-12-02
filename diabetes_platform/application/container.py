"""Compose resources once, start and close them with the application lifespan."""

import asyncio

# 模块说明：组装层（组合根）——全项目唯一一处决定"用哪个具体实现"的地方，实现依赖倒置的注入点。
import json  # 标准库：读取合成日报 JSON 文件
import logging  # 标准库：记录模型加载失败等警告日志

from diabetes_platform.agents.attribution_agent import AttributionAgent
from diabetes_platform.agents.data_agent import DataAgent
from diabetes_platform.agents.personal_data_agent import PersonalDataAgent
from diabetes_platform.agents.health_assistant import HealthAssistant
from diabetes_platform.domain.personal.memory import MemoryService
from diabetes_platform.infrastructure.database.assistant import AssistantRepository
from diabetes_platform.core.errors import (
    PredictionUnavailable,  # 项目自定义异常：预测器不可用（可容忍，只降级）
)
from diabetes_platform.domain.analytics.business_dashboard import (
    BusinessDashboardService,
)
from diabetes_platform.domain.analytics.dashboard import (
    DashboardService,  # 仪表盘服务（聚合统计）
)
from diabetes_platform.domain.graph.service import GraphAugmentedKnowledge, GraphService
from diabetes_platform.domain.health.extraction import (
    ExtractionService,  # 【补齐】特征抽取服务：自由文本 -> 候选问卷
)
from diabetes_platform.domain.health.evaluation import EvaluationService
from diabetes_platform.infrastructure.database.evaluation import EvaluationRepository
from diabetes_platform.domain.health.service import (
    HealthService,  # 健康领域服务（预测+检索+生成编排）
)
from diabetes_platform.domain.identity.service import (
    IdentityService,  # 【补齐】身份领域服务：注册/登录（密码哈希、令牌签发）
)
from diabetes_platform.domain.knowledge.ingestion import IngestionService
from diabetes_platform.domain.knowledge.service import ReviewedKnowledge
from diabetes_platform.domain.personal.files import PersonalFileService
from diabetes_platform.domain.personal.parsing import PersonalParsingService
from diabetes_platform.domain.personal.service import (
    PersonalService,  # 【补齐】个人记录领域服务：测评落库、对比、会话轮次
)
from diabetes_platform.domain.runtime.service import RunService
from diabetes_platform.infrastructure.analytics.metadata import MetadataIndex
from diabetes_platform.infrastructure.analytics.store import AnalyticsRepository
from diabetes_platform.infrastructure.database.graph import GraphRepository
from diabetes_platform.infrastructure.database.knowledge import KnowledgeRepository
from diabetes_platform.infrastructure.database.personal import (
    PersonalStore,  # 【补齐】个人数据仓储：SQLite 持久化（用户/会话/测评/消息）
)
from diabetes_platform.infrastructure.database.personal_analytics import (
    PersonalAnalyticsRepository,
)
from diabetes_platform.infrastructure.database.private_files import (
    PrivateFileRepository,
)
from diabetes_platform.infrastructure.documents.blobs import BlobStore
from diabetes_platform.infrastructure.documents.mineru import (
    MinerUClient,
    RemotePending,
)
from diabetes_platform.infrastructure.documents.parser import DocumentParser
from diabetes_platform.infrastructure.documents.pdf_tools import PDFTools
from diabetes_platform.infrastructure.documents.private_blobs import PrivateBlobStore
from diabetes_platform.infrastructure.graph.neo4j import Neo4jGraph
from diabetes_platform.infrastructure.llm.gateway import (
    LLMGateway,  # 大模型调用网关的具体实现
)
from diabetes_platform.infrastructure.llm.ingestion import VisionCaptioner
from diabetes_platform.infrastructure.ml.predictor import (
    Predictor,  # ML 预测器的具体实现
)
from diabetes_platform.infrastructure.observability import Observability
from diabetes_platform.infrastructure.retrieval.bge_m3 import BgeM3Embedder
from diabetes_platform.infrastructure.retrieval.managed import (
    BGEReranker,
    EmbeddingClient,
    VectorIndex,
    lexical_search,
)
from diabetes_platform.infrastructure.retrieval.web_search import MCPWebSearch
from diabetes_platform.infrastructure.runtime.store import RunStore
from diabetes_platform.infrastructure.security.key_client import FileKeyClient

logger = logging.getLogger(__name__)  # 本模块日志器：记录组装过程中的非致命告警


class Services:  # 服务容器：应用启动时组装一次，全局共享各服务实例（简单版依赖注入容器）
    def __init__(
        self, settings, predictor=None, gateway=None, graph_driver=None
    ):  # settings 必传；predictor/gateway 允许外部注入以便测试替换
        self.settings = settings  # 保存配置对象
        self.observer = Observability(settings)
        self.guides = json.loads(settings.knowledge_file.read_text(encoding="utf-8"))
        self.dashboard = DashboardService(
            json.loads(settings.demo_file.read_text(encoding="utf-8"))
        )
        self.predictor = (
            predictor if predictor is not None else Predictor(settings.model_dir)
        )  # 未注入则用真实实现：基于配置的模型目录创建预测器
        try:
            self.predictor.load()  # 启动时立即加载并校验模型（哈希/特征名/版本三道校验）
        except PredictionUnavailable:  # 模型缺失/损坏属于"可容忍降级"：不崩溃
            logger.warning(
                "Classifier unavailable; knowledge functions remain usable"
            )  # 创建知识检索器：加载 knowledge.json（不存在会直接抛错，属启动期必需资产）
        self.gateway = gateway if gateway is not None else LLMGateway(settings)
        # Both repository modules register tables in the same metadata before create_all.
        self.store = PersonalStore(settings.personal_db)
        self.evaluations = EvaluationService(EvaluationRepository(self.store.engine))
        self.file_repo = PrivateFileRepository(self.store.engine)
        self.private_blobs = PrivateBlobStore(settings)
        self.file_keys = FileKeyClient(settings.private_key_service_url)
        self.personal_files = PersonalFileService(
            self.file_repo, self.private_blobs, self.file_keys
        )
        self.knowledge_repo = KnowledgeRepository(self.store.engine)
        self.embedder = (
            BgeM3Embedder(settings)
            if settings.embedding_backend == "bge_m3"
            else EmbeddingClient(settings)
        )
        self.vectors = VectorIndex(settings, self.embedder)
        self.blobs = BlobStore(settings)
        self.parser = DocumentParser(
            MinerUClient(
                settings.mineru_url,
                settings.mineru_api_key,
                settings.mineru_tier,
                total_timeout=settings.mineru_total_timeout,
            ),
            PDFTools(settings),
        )
        self.personal_parsing = PersonalParsingService(
            self.file_repo, self.private_blobs, self.file_keys, self.parser.pdf
        )
        self.personal_files.parsing = self.personal_parsing
        self.knowledge = ReviewedKnowledge(
            self.knowledge_repo,
            self.vectors,
            BGEReranker(settings.reranker_model, settings),
            self.gateway,
            settings,
            lexical_search,
            MCPWebSearch(settings),
        )
        self.knowledge.observer = self.observer
        self.gateway.observer = self.observer
        self.graph_repo = GraphRepository(self.store.engine)
        self.graph_adapter = Neo4jGraph(settings, graph_driver)
        self.graph = GraphService(
            self.graph_repo, self.knowledge_repo, self.graph_adapter, self.gateway
        )
        self.knowledge = GraphAugmentedKnowledge(
            self.knowledge, self.graph, settings.graph_rag_enabled
        )  # 未注入则用真实网关：封装 litellm 调用与输出校验
        self.health = HealthService(
            self.predictor,
            self.knowledge,
            self.gateway,
            settings.mode,
            self.knowledge_repo,
            settings=settings,
        )  # 【补齐】创建个人数据仓储：打开/初始化 personal.sqlite（建表+外键钩子）；路由层经 services.store 直接读写
        self.health.observer = self.observer
        self.identity = IdentityService(
            self.store
        )  # 【补齐】组装身份服务：注入仓储；服务内部自备 dummy_hash 防用户名枚举计时攻击
        self.personal = PersonalService(
            self.store, self.health
        )  # 【补齐】组装个人记录服务：把仓储与健康服务注入——测评落库/历史对比/会话轮次都在它上面叠加
        self.personal_data_agent = PersonalDataAgent(
            PersonalAnalyticsRepository(self.store.engine), self.predictor
        )
        self.assistant_repo = AssistantRepository(self.store)
        self.memory = MemoryService(self.assistant_repo)
        self.personal.memory = self.memory
        self.assistant = HealthAssistant(
            self.assistant_repo, self.memory, self.personal_data_agent, self.health, self.observer
        )
        self.extraction = ExtractionService(
            self.gateway
        )  # 【补齐】组装特征抽取服务：注入网关（extract 任务），模型输出再过领域校验成候选问卷
        self.analytics_repo = AnalyticsRepository(settings.analytics_read_url)
        self.metadata_index = MetadataIndex(settings, self.vectors, self.analytics_repo)
        self.data_agent = DataAgent(
            self.analytics_repo,
            self.metadata_index,
            self.gateway,
            settings.mode,
            settings,
        )
        self.attribution_agent = AttributionAgent(self.data_agent)
        self.business_dashboard = BusinessDashboardService(
            self.data_agent, self.analytics_repo
        )
        self.run_store = RunStore(settings)
        self.runs = RunService(self.run_store, self.data_agent, self.attribution_agent)
        self.ingestion = IngestionService(
            self.knowledge_repo,
            self.parser,
            self.blobs,
            self.vectors,
            self.embedder,
            RemotePending,
            VisionCaptioner(settings),
            settings=settings,
            observer=self.observer,
        )

    async def start(self):
        await self.personal_parsing.start()
        await self.ingestion.seed_guides(self.guides)
        await self.vectors.index(self.knowledge_repo.active_chunks())
        await self.graph_adapter.start()
        await self.metadata_index.start()
        await self.runs.start()
        await self.ingestion.start()

    async def close(self):  # 【补齐】关闭容器：应用停机时释放数据库连接池
        try:
            await self.runs.close()
            await self.ingestion.close()
            await self.personal_parsing.close()
            await asyncio.gather(
                self.graph_adapter.close(),
                self.metadata_index.close(),
                self.vectors.close(),
                return_exceptions=True,
            )
        finally:
            await self.analytics_repo.aclose()
            await asyncio.to_thread(self.observer.close)
            self.store.close()  # 丢弃引擎持有的全部连接（engine.dispose）


# 早期阶段学习批注保留区：相关接口已演进，当前行为以上方实现与第三至八阶段教程为准。
# 本地词法检索的具体实现
# 记警告：预测不可用，但问卷与知识功能不受影响
# 组装健康服务：把预测器/检索器/网关/模式注入领域服务
# 读取合成日报数据（demo_daily.json），同样属启动期必需资产
# 组装仪表盘服务：注入日报记录供聚合统计
