# 糖尿病预测与智慧问答系统

面向个人健康管理的学习与研究项目，提供问卷辅助测评、可追溯知识问答、个人历史查询和变化分析，并区分普通用户与管理员入口。

项目重点是知识版本、模型调用、异步任务和个人数据之间的工程边界。模型分数属于研究分类输出，不作确诊概率。

**快速入口：** [源码学习目录](doc/源码理解/README.md) · [五项深化记录](doc/五项深化实施记录.md) · [实验与验证](reports/README.md) · [公开配置](config/settings.yaml)

## 核心实现

| 模块 | 实现与技术难点 |
| --- | --- |
| 知识加工与检索 | MinerU/PyMuPDF解析，保留正文、表格、页码和来源映射；审核发布与有效版本过滤；BGE-M3、BM25、RRF、BGE-Reranker及动态证据选择 |
| 问答与流式响应 | LangGraph编排理解、澄清、检索和生成；Qwen/LiteLLM结构化输出；SSE有界队列、背压、超时、断连取消及失败草稿清除 |
| 上下文与工具 | 保留命中小片段，按字节和配置的Token预算选择证据、历史、偏好；统一工具契约、有限重试、总预算与执行资格检查 |
| 个人历史分析 | 自然语言转受控计划，SQLAlchemy构造本人查询；趋势、两次/两期比较；按问卷及模型版本分组，避免跨版本直接比较分数 |
| 异步任务可靠性 | 公共文档可用Redis/Celery执行；事务Outbox衔接落库与投递，租约和执行令牌阻止旧Worker覆盖任务状态 |
| 资料与权限 | 会话身份与用户归属校验；个人文件AES-GCM加密、独立密钥服务、用途授权与撤销；模型外发单独确认 |
| 辅助测评与管理分析 | 16项问卷校验与scikit-learn分类器；管理员受限NL2SQL、SQLGlot检查、统计归因与问答复核 |

**主要技术：** Python、FastAPI、Pydantic、LangGraph、Qwen、LiteLLM、BGE-M3、BM25、Qdrant、BGE-Reranker、SQLAlchemy、SQLGlot、Redis、Celery、MinIO、React、TypeScript、ECharts。Langfuse、RAGAS及外部基础设施按需启用。

## 本地启动

需要Python 3.12/3.13、uv，以及用于构建前端的Node.js/npm。以下命令使用PowerShell，在仓库根目录执行。

~~~powershell
git clone https://github.com/XVI99/diabetes-health-assistant.git
Set-Location diabetes-health-assistant
uv sync --frozen
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
Set-Location frontend
npm ci
npm run build
Set-Location ..
uv run --frozen python -m scripts.check_config
uv run --frozen python -m uvicorn diabetes_platform.main:app --host 127.0.0.1 --port 5001
~~~

打开 [登录/工作台](http://127.0.0.1:5001/console) 或 [API文档](http://127.0.0.1:5001/docs)。

默认配置为demo：不调用云端大模型，未配置Embedding时明确使用词法检索。先注册自己的普通账号；管理员由本机维护者对已存在账号执行以下命令授予，网页注册不能选择管理员：

~~~powershell
uv run --frozen python -m scripts.manage_users --username 你注册的用户名 --role admin
~~~

仓库不包含训练好的分类器、Embedding/精排权重、个人数据库或本机服务凭据。没有可信分类器时，预测功能受控不可用，其余能力按配置提供；不会用假分数替代模型结果。

要复现研究分类器，可使用仓库中的公开BRFSS派生CSV：

~~~powershell
uv run --frozen python -m scripts.train_classifier --output artifacts/reproduced-classifier
~~~

脚本输出实验报告与 `bundle`，不会自动替换服务模型。核对结果后，可在本机忽略的YAML覆盖层将 `paths.model_dir` 指向该bundle。已有可信模型目录可通过 `python -m scripts.prepare_assets --source 你的模型目录` 准备；只加载自己信任的joblib产物。

## 按需启用外部能力

- 在线问答：在本机配置 `LLM_MODE=live`、模型地址与自己的API Key，每次个人数据使用仍按接口范围确认。
- 本地BGE、重排和MinIO适配：按需安装 `uv sync --frozen --extra embedding --extra retrieval`，再准备实际权重与服务。
- PDF结构解析、OCR、对象存储、Qdrant、Redis/Celery、MySQL等各有独立配置，入口见 [阶段阅读路线](doc/03至08阶段代码阅读路线.md)。
- Docker配置在 deploy（本机资料：`deploy`），属于可选运行方式；配置文件存在不代表外部服务已经自动就绪。

公开默认参数在 `config/settings.yaml`，凭据模板为 `.env.example`。`.env`、`*.local.yaml`、运行数据库和本机密钥不进入Git。新增环境的具体资产准备应按所启用模块执行。

## 验证与复算

~~~powershell
uv run --frozen python -m pytest tests -q
Set-Location frontend
npm run lint
npm test
npm run build
~~~

[公开验证材料](reports/README.md) 区分真实本地模型、真实云端输出、合成工程样例和程序测试。检索实验保留逐题排名及丢失阶段；阈值只在开发题上校准。没有把小样本检索、偏好提取或引用存在性检查包装成医学问答准确率。

重新运行真实模型脚本前查看 `--help` 和调用预算；云端实验需要明确的 `--allow-live`，可能产生模型服务费用。普通回归测试隔离本机凭据，使用临时数据库与受控替身。

## 资料和课程

- [源码理解：26课、83个短单元](doc/源码理解/README.md)，包含上下页导航和学习进度模板。
- [完整合并版](doc/核心源码理解.md)，用于全文检索；课程中的实验日期与当前测试日期分别说明。
- [公共知识资料来源](doc/配套数据/公共知识库资料_20261027/README.md)，保留来源与采集记录。第三方PDF下载件和封面预览保留在本机，不随代码分发；需要时从原站获取。
- [合成练习与公开调查数据说明](doc/配套数据/README.md)，合成测评、统计及训练格式样例不当作真实患者数据。
- [历史本机联调](doc/历史本机联调.md) 保留原开发工作站的详细过程；新机器以本页启动说明和公开配置为准。

课程参考：[Hello-Agents](https://github.com/datawhalechina/hello-agents)、[All-in-RAG](https://github.com/datawhalechina/all-in-rag)。实验结论以本仓库代码、输入和报告为准。
