# 模块说明：知识库仓储层——版本化知识文档、入库任务、问答留痕与反馈的全部 SQL 读写。
# 与 personal.py 同风格：短连接、参数绑定防注入、写操作用 begin() 事务包住保证原子性。

import time
from datetime import UTC, datetime  # 标准库：版本创建时间的 UTC ISO 字符串
from uuid import uuid4  # 标准库：生成 UUID v4 作为各类记录 id

from sqlalchemy import (  # SQLAlchemy Core 的增删改查构造器
    delete,
    insert,
    select,
    update,
)

from diabetes_platform.core.errors import (
    AppError,  # 项目自定义应用异常（携带 HTTP 状态码）
)

from .ingestion_delivery import DeliveryRecords, ingestion_deliveries
from .ingestion_records import IngestionRecords, ingestion_nodes, ingestion_reports
from .knowledge_tables import (  # 同包五张表定义
    answer_feedback,
    answer_traces,
    ingestion_tasks,
    knowledge_documents,
    knowledge_versions,
)


def new_id():  # 生成新 UUID 字符串（版本/文档/任务/留痕/反馈的统一 id 生成器）
    return str(uuid4())  # 随机 UUID，几乎不可能冲突


class KnowledgeRepository(
    IngestionRecords, DeliveryRecords
):  # 知识库仓储：接收外部传入的 engine（与 PersonalStore 共用同一个 SQLite 引擎/库）
    def __init__(self, engine):  # engine：由容器层创建并传入，不在本类自建
        self.engine = engine  # 保存引擎引用

    def has_title(self, title):  # 判断同名标题文档是否已存在（入库前防重检查）
        with self.engine.connect() as connection:  # 只读连接
            return (
                connection.scalar(
                    select(knowledge_documents.c.id).where(
                        knowledge_documents.c.title == title
                    )
                )  # scalar：取单值（命中行的 id），无行返回 None
                is not None  # 有 id 即存在
            )

    def active_chunks(self):  # 汇总全部"当前生效版本"的检索分块——重建检索索引用
        with self.engine.connect() as connection:  # 只读
            rows = (
                connection.execute(
                    # 版本表连接文档表：只取文档指针 active_version 指向的那个版本（每个文档仅一个生效版本）
                    select(knowledge_versions.c.chunks)
                    .join(
                        knowledge_documents,
                        knowledge_documents.c.active_version == knowledge_versions.c.id,
                    )
                    .where(
                        knowledge_versions.c.status == "published"
                    )  # 且该版本状态必须是已发布
                )
                .scalars()  # 只取 chunks 单列
                .all()  # 每行是一个"分块数组"（JSON）
            )
        return [
            chunk for chunks in rows for chunk in chunks
        ]  # 双层循环展平：[[块,块],[块]] -> [块,块,块]

    def version(self, version_id):  # 取单个版本详情（联文档表带出标题）
        with self.engine.connect() as connection:  # 只读
            row = (
                connection.execute(
                    select(
                        knowledge_versions, knowledge_documents.c.title
                    )  # 版本全部列 + 所属文档标题
                    .join(
                        knowledge_documents,
                        knowledge_documents.c.id == knowledge_versions.c.document_id,
                    )  # 按外键连接
                    .where(knowledge_versions.c.id == version_id)  # 指定版本
                )
                .mappings()
                .first()  # 主键查询最多一行
            )
        if not row:  # 版本不存在
            raise AppError("知识版本不存在", 404)  # 404
        # 返回版本详情字典
        return dict(
            row, import_report=self.import_report(version_id)
        )  # 返回版本详情字典及可空导入报告

    def document_versions(self, limit=50):  # 列出最近的版本（管理页浏览用，默认50条）
        with self.engine.connect() as connection:  # 只读
            rows = (
                connection.execute(
                    select(  # 只取列表页需要的字段，不拉 pages/chunks 大 JSON
                        knowledge_versions.c.id,  # 版本 id
                        knowledge_versions.c.document_id,  # 所属文档
                        knowledge_documents.c.title,  # 文档标题（联表带出）
                        knowledge_versions.c.status,  # 版本状态
                        knowledge_versions.c.created_at,  # 创建时间
                        knowledge_versions.c.source_kind,  # 来源类型
                        knowledge_versions.c.category,  # 分类
                    )
                    .join(
                        knowledge_documents,
                        knowledge_documents.c.id == knowledge_versions.c.document_id,
                    )  # 连接文档表
                    .order_by(knowledge_versions.c.created_at.desc())  # 最新在前
                    .limit(limit)  # 限量
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]  # 转字典列表

    def create_version(  # 新建版本：同标题复用已有文档，否则建新文档；整段在单事务内完成
        self,
        title,
        source_url,
        source_kind,
        sha256,
        pages,
        chunks,
        assets,
        version_id,
        category="health_education",
        report=None,
    ):  # version_id 由调用方预生成（任务表 version_id 列要先记它）
        with (
            self.engine.begin() as connection
        ):  # 写事务：文档存在性检查与插入必须原子，防并发建出重复文档
            self.assert_delivery(connection, version_id=version_id)
            existing = (
                connection.execute(
                    select(knowledge_versions).where(
                        knowledge_versions.c.id == version_id
                    )
                )
                .mappings()
                .first()
            )
            if existing is not None:
                if existing["sha256"] != sha256:
                    raise AppError("续跑版本与原文件不一致", 409)
                stored_report = self.import_report(version_id, connection)
                if (
                    existing["status"] != "draft"
                    or not report
                    or not stored_report
                    or stored_report.get("task_id") != report.get("task_id")
                ):
                    raise AppError("仅同一任务尚未完成的草稿允许续跑更新", 409)
                # persist事务提交后若进程中断，重新执行的图片对象标识可能变化。
                # 必须原子替换本次完整快照及报告，不能只因原件哈希相同而保留旧产物。
                connection.execute(
                    update(knowledge_versions)
                    .where(knowledge_versions.c.id == version_id)
                    .values(
                        pages=pages,
                        chunks=chunks,
                        assets=assets,
                        source_url=source_url,
                        source_kind=source_kind,
                        category=category,
                    )
                )
                connection.execute(
                    update(ingestion_reports)
                    .where(ingestion_reports.c.version_id == version_id)
                    .values(report=report)
                )
                return existing["document_id"]
            document_id = connection.scalar(
                select(knowledge_documents.c.id).where(
                    knowledge_documents.c.title == title
                )  # 按标题查已有文档
            )
            if document_id is None:  # 文档不存在
                document_id = new_id()  # 生成新文档 id
                connection.execute(
                    insert(knowledge_documents).values(id=document_id, title=title)
                )  # 建新文档（active_version 留空）
            connection.execute(  # 插入版本行（不改 active_version：草稿须先审查再发布）
                insert(knowledge_versions).values(
                    id=version_id,  # 版本 id（任务已记录）
                    document_id=document_id,  # 归属文档
                    source_url=source_url,  # 来源地址
                    source_kind=source_kind,  # 来源类型
                    sha256=sha256,  # 内容哈希
                    pages=pages,  # 解析页 JSON
                    chunks=chunks,  # 检索分块 JSON
                    assets=assets,  # 附属资源 JSON
                    status="draft",  # 初始状态：草稿
                    category=category,  # 分类（默认健康教育）
                    created_at=datetime.now(UTC).isoformat(),  # 创建时间
                )
            )
            if report is not None:
                connection.execute(
                    insert(ingestion_reports).values(
                        version_id=version_id, report=report
                    )
                )
        return document_id  # 返回文档 id（供任务/后续操作关联）

    def publish(
        self, version_id, reviewer_id, review=None
    ):  # 发布版本：审查通过后三步切换，单事务保证一致性
        self.assert_controller()  # Workers create drafts; only the review path publishes.
        with self.engine.begin() as connection:  # 写事务
            row = (
                connection.execute(
                    select(knowledge_versions).where(
                        knowledge_versions.c.id == version_id
                    )
                )  # 先取目标版本
                .mappings()
                .first()
            )
            if not row or row["status"] == "retired":  # 版本不存在或已退役
                raise AppError(
                    "版本不存在或已停用，不能直接发布", 409
                )  # 409：不允许复活退役版本
            if row["status"] == "published":
                return  # 幂等发布不覆盖已有审核记录。
            self.check_publication(row, reviewer_id, review, connection)
            connection.execute(  # 第一步：把该文档当前已发布的旧版本置为 retired（同一文档同时只有一个生效版本）
                update(knowledge_versions)
                .where(
                    knowledge_versions.c.document_id == row["document_id"],
                    knowledge_versions.c.status
                    == "published",  # 同文档 + published 状态
                )
                .values(status="retired")  # 旧版退役（数据保留可回溯）
            )
            connection.execute(  # 第二步：目标版本转 published，并记下审查人
                update(knowledge_versions)
                .where(knowledge_versions.c.id == version_id)
                .values(
                    status="published", reviewed_by=reviewer_id
                )  # 审查人留痕：谁批准的
            )
            connection.execute(  # 第三步：文档的 active_version 指针指向新版本
                update(knowledge_documents)
                .where(knowledge_documents.c.id == row["document_id"])
                .values(active_version=version_id)  # 检索从此刻起用新版本内容
            )

    def retire(self, version_id):  # 停用版本（下线但不删除，历史保留）
        self.assert_controller()
        with self.engine.begin() as connection:  # 写事务
            connection.execute(  # 目标版本状态置 retired
                update(knowledge_versions)
                .where(knowledge_versions.c.id == version_id)
                .values(status="retired")
            )
            connection.execute(  # 若文档指针正指向该版本，同步清空指针（该文档暂时没有生效版本）
                update(knowledge_documents)
                .where(knowledge_documents.c.active_version == version_id)
                .values(active_version=None)  # 清空后 active_chunks 不再包含它
            )

    def task(self, task_id):  # 取单个入库任务详情
        with self.engine.connect() as connection:  # 只读
            row = (
                connection.execute(
                    select(ingestion_tasks).where(ingestion_tasks.c.id == task_id)
                )
                .mappings()
                .first()
            )  # 主键查单行
        if not row:  # 任务不存在
            raise AppError("导入任务不存在", 404)  # 404
        # 返回任务字典（含 status/request/remote/error）
        return dict(row, nodes=self.node_history(task_id))  # 返回任务字典与全部节点尝试

    def create_task(self, owner_id, request):  # 新建入库任务（排队等待后台处理）
        self.assert_controller()
        task_id = new_id()  # 预生成任务 id
        with self.engine.begin() as connection:  # 写事务
            connection.execute(
                insert(ingestion_tasks).values(
                    id=task_id, owner_id=owner_id, status="queued", request=request
                )  # 初始状态 queued；request=原始请求 JSON
            )
            connection.execute(insert(ingestion_deliveries).values(
                task_id=task_id, dispatch_after=0, lease_until=0, attempts=0,
            ))
        return task_id  # 返回任务 id 供前端轮询

    def update_task(
        self, task_id, **values
    ):  # 更新任务字段（状态机推进/status、version_id、remote、error 均可）
        with self.engine.begin() as connection:  # 写事务
            self.assert_delivery(connection, task_id=task_id)
            connection.execute(
                update(ingestion_tasks)
                .where(ingestion_tasks.c.id == task_id,
                       ingestion_tasks.c.status != "canceled" if values.get("status") != "canceled" else True)
                .values(**values)
            )  # 参数化更新

    def recent_duplicate(self, signature):
        with self.engine.connect() as connection:
            row = connection.execute(select(ingestion_tasks).where(
                ingestion_tasks.c.request["parse_signature"].as_string() == signature,
                ingestion_tasks.c.status.in_(["queued", "running", "completed", "waiting_remote", "waiting_password"]),
            ).limit(1)).mappings().first()
        return dict(row) if row else None

    def start_queued(self, task_id):
        with self.engine.begin() as connection:
            self.assert_delivery(connection, task_id=task_id)
            result = connection.execute(update(ingestion_tasks).where(
                ingestion_tasks.c.id == task_id, ingestion_tasks.c.status == "queued",
            ).values(status="running", error=None))
        return result.rowcount == 1

    def finish_running(self, task_id, **values):
        with self.engine.begin() as connection:
            self.assert_delivery(connection, task_id=task_id)
            result = connection.execute(update(ingestion_tasks).where(
                ingestion_tasks.c.id == task_id, ingestion_tasks.c.status == "running",
            ).values(**values))
        return result.rowcount == 1

    def cancel_task(self, task_id):
        self.assert_controller()
        with self.engine.begin() as connection:
            result = connection.execute(update(ingestion_tasks).where(
                ingestion_tasks.c.id == task_id,
                ingestion_tasks.c.status.not_in(["completed", "failed", "canceled"]),
            ).values(status="canceled", error="维护人员取消"))
        return result.rowcount == 1

    def claim_resume(
        self, task_id, remote
    ):  # 认领续跑：把等待远端/被中断的任务重新置回队列
        self.assert_controller()
        with self.engine.begin() as connection:  # 写事务
            result = connection.execute(
                # 条件更新（乐观锁思想）：仅当状态仍是 waiting_remote 或 interrupted 才允许置为 queued
                update(ingestion_tasks)
                .where(
                    ingestion_tasks.c.id == task_id,
                    ingestion_tasks.c.status.in_(["waiting_remote", "interrupted", "waiting_password"]),
                    ~ingestion_tasks.c.id.in_(select(ingestion_deliveries.c.task_id).where(
                        ingestion_deliveries.c.token.is_not(None),
                        ingestion_deliveries.c.lease_until > time.time(),
                    )),
                )
                .values(
                    status="queued", remote=remote, error=None
                )  # 写入最新远端状态并清空旧错误
            )
            if result.rowcount != 1:  # 影响行数不为 1：状态已被别人改过（或任务不存在）
                raise AppError(
                    "任务已被继续或状态不允许继续", 409
                )  # 409：防止两个操作者同时续跑同一任务导致远端重复提交
            connection.execute(update(ingestion_deliveries).where(
                ingestion_deliveries.c.task_id == task_id,
            ).values(dispatch_after=0))

    def mark_interrupted(self):  # 启动期清扫：把上一进程遗留的进行中任务全部标记为中断
        self.assert_controller()
        with self.engine.begin() as connection:  # 写事务
            connection.execute(
                update(ingestion_tasks)
                .where(
                    ingestion_tasks.c.status.in_(["queued", "running"])
                )  # 只处理上次还在排队/运行的任务
                .values(
                    status="interrupted",
                    error="进程曾退出；检查任务后显式继续，不自动重复提交远端解析",
                )  # 状态置 interrupted + 说明性错误信息
            )  # 设计考量：不自动重跑——远端解析（MinerU）可能已扣费/进行中，重复提交有风险，必须人工显式继续
            connection.execute(
                update(ingestion_nodes)
                .where(ingestion_nodes.c.status == "running")
                .values(status="interrupted", error="进程退出，需显式继续")
            )

    def trace(
        self, owner_id, question, result, conversation_id
    ):  # 记录一次问答留痕（审查用）
        trace_id = new_id()  # 预生成留痕 id
        with self.engine.begin() as connection:  # 写事务
            connection.execute(
                insert(answer_traces).values(  # 落库
                    id=trace_id,
                    owner_id=owner_id,
                    question=question,
                    result=result,
                    conversation_id=conversation_id,  # 完整问题与结果整包保存
                )
            )
        return trace_id  # 返回留痕 id（前端据此提交反馈）

    def discard_trace(self, owner_id, trace_id):  # 删除留痕（归属过滤：只能删自己的）
        with self.engine.begin() as connection:  # 写事务
            connection.execute(  # 双条件删除：id 匹配 + 归属本人；反馈经 CASCADE 连带删除
                delete(answer_traces).where(
                    answer_traces.c.id == trace_id, answer_traces.c.owner_id == owner_id
                )
            )

    def feedback(self, owner_id, trace_id, category, comment):  # 对某次回答提交反馈
        with self.engine.begin() as connection:  # 写事务：归属校验与插入原子完成
            owned = connection.scalar(  # 先校验留痕存在且属于本人
                select(answer_traces.c.id).where(
                    answer_traces.c.id == trace_id, answer_traces.c.owner_id == owner_id
                )  # 双条件
            )
            if not owned:  # 留痕不存在或不属于该用户
                raise AppError("回答记录不存在", 404)  # 统一 404 不泄露他人记录
            identifier = new_id()  # 生成反馈 id
            connection.execute(
                insert(answer_feedback).values(  # 插入反馈
                    id=identifier,
                    owner_id=owner_id,
                    trace_id=trace_id,
                    category=category,
                    comment=comment,  # 分类（如 useful/wrong）+ 评论
                )
            )
        return {"id": identifier, "saved": True}  # 返回反馈 id 与成功标志
