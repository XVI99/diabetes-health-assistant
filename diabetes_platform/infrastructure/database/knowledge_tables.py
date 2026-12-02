# 模块说明：知识库管理相关的表定义（SQLAlchemy Core）——文档版本化、入库任务、问答留痕与反馈。
# 设计主线：knowledge_documents(逻辑文档) -> knowledge_versions(不可变版本) 分离，
# 每次修改都生成新版本，历史版本保留可回溯；入库走 ingestion_tasks 异步任务；回答留痕 answer_traces 供人工审查与反馈。

from sqlalchemy import JSON, Column, ForeignKey, String, Table, Text  # SQLAlchemy Core：JSON 列、列定义、外键、字符串/长文本、表对象

from .models import metadata  # 复用 models.py 的元数据容器：全部表注册到同一个 metadata，个人表与知识表一起建/一起管理

knowledge_documents = Table(  # 知识文档表：逻辑层的"一篇文档"（同一文档的多个历史版本都指向它）
    "knowledge_documents",  # 表名
    metadata,  # 归属统一元数据
    Column("id", String(36), primary_key=True),  # 文档 id：UUID 字符串主键
    Column("title", String(200), nullable=False, unique=True),  # 文档标题：最长200，唯一——同标题文档不允许重复建
    Column("active_version", String(36)),  # 当前生效版本的 id（指向 knowledge_versions.id）：可空表示还没有任何可用版本；更新时只改这一指针即完成"版本切换"
)
knowledge_versions = Table(  # 知识版本表：物理层的"一份不可变内容快照"（解析后的页/分块/资源全存 JSON）
    "knowledge_versions",  # 表名
    metadata,  # 归属统一元数据
    Column("id", String(36), primary_key=True),  # 版本 id：UUID 主键（被 documents.active_version 指向）
    Column("document_id", ForeignKey("knowledge_documents.id"), nullable=False, index=True),  # 归属文档：外键；带索引（按文档查全部版本的高频路径）
    Column("sha256", String(64), nullable=False),  # 版本内容哈希：64 字符（SHA-256 十六进制）——完整性校验 + 去重依据
    Column("status", String(24), nullable=False),  # 版本状态：如 parsing(解析中)/active(生效)/retired(退役)——入库是异步流程，状态机推进
    Column("source_url", Text, nullable=False),  # 来源地址：文档的原始出处 URL（可追溯）
    Column("source_kind", String(32), nullable=False),  # 来源类型：如 web/上传文件 等，标注抓取方式
    Column("category", String(32), nullable=False, server_default="health_education"),  # 分类：服务端默认 health_education（与个人测评知识库区分）
    Column("pages", JSON, nullable=False),  # 解析出的"页"结构：MinerU 等解析器输出的页面级 JSON
    Column("chunks", JSON, nullable=False),  # 检索用"分块"：正文切块后的 JSON——检索与喂给 LLM 的最小单元
    Column("assets", JSON, nullable=False),  # 附属资源清单：图片等资源的引用 JSON
    Column("created_at", String(40), nullable=False),  # 创建时间：ISO 字符串
    Column("reviewed_by", String(36)),  # 审查人用户 id：可空——人工审核通过的版本才有资格转正生效
)
ingestion_tasks = Table(  # 入库任务表：记录每次文档入库的异步过程（上传 -> 解析 -> 分块 -> 审查 -> 生效）
    "ingestion_tasks",  # 表名
    metadata,  # 归属统一元数据
    Column("id", String(36), primary_key=True),  # 任务 id：UUID 主键
    Column("owner_id", ForeignKey("users.id"), nullable=False),  # 发起人：外键指向 users——只有登录用户能发起入库
    Column("status", String(24), nullable=False),  # 任务状态：pending/running/done/failed 等状态机
    Column("request", JSON, nullable=False),  # 原始请求参数：URL/文件信息等 JSON——任务可追溯
    Column("version_id", String(36)),  # 产出的版本 id：可空（失败的Task没有产出）；成功后指向 knowledge_versions
    Column("remote", JSON),  # 外部服务的中间状态：MinerU/MinIO 等远端信息 JSON，断点续跑用
    Column("error", Text),  # 失败原因：可空，失败时记录错误文本
)
answer_traces = Table(  # 问答留痕表：记录会话内每次问答的完整结果（供审查/评估/反馈定位）
    "answer_traces",  # 表名
    metadata,  # 归属统一元数据
    Column("id", String(36), primary_key=True),  # 留痕 id：UUID 主键
    Column("owner_id", ForeignKey("users.id"), nullable=False, index=True),  # 提问用户：带索引（按用户审查其问答的高频路径）
    Column("conversation_id", ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),  # 归属会话：删会话连带删留痕（不留孤儿数据）
    Column("question", Text, nullable=False),  # 用户原问题
    Column("result", JSON, nullable=False),  # 完整回答结果：答案/引用/证据等整包 JSON，供事后核查引用真实性
)
answer_feedback = Table(  # 问答反馈表：用户对某次回答的评价（好坏/评论），挂在留痕上
    "answer_feedback",  # 表名
    metadata,  # 归属统一元数据
    Column("id", String(36), primary_key=True),  # 反馈 id：UUID 主键
    Column("trace_id", ForeignKey("answer_traces.id", ondelete="CASCADE"), nullable=False),  # 指向被评价的留痕：删留痕连带删反馈
    Column("owner_id", ForeignKey("users.id"), nullable=False),  # 评价人用户 id
    Column("category", String(24), nullable=False),  # 评价分类：如 useful(有用)/wrong(有误)/unsafe(不安全) 等枚举
    Column("comment", String(500), nullable=False),  # 文字评论：最长500
)