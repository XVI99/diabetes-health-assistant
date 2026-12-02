"""新增表保存节点尝试、产物和审核报告；不ALTER旧表，也不重建旧数据。"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Column,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    insert,
    select,
    update,
)

from diabetes_platform.core.errors import AppError

from .models import metadata

ingestion_nodes = Table(
    "knowledge_ingestion_nodes",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("task_id", ForeignKey("ingestion_tasks.id"), nullable=False, index=True),
    Column("node", String(32), nullable=False),
    Column("label", String(64), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("status", String(24), nullable=False),
    Column("started_at", String(40), nullable=False),
    Column("finished_at", String(40)),
    Column("error", Text),
    Column("summary", JSON, nullable=False),
    Column("warnings", JSON, nullable=False),
    Column("artifacts", JSON, nullable=False),
)
ingestion_reports = Table(
    "knowledge_import_reports",
    metadata,
    Column("version_id", ForeignKey("knowledge_versions.id"), primary_key=True),
    Column("report", JSON, nullable=False),
)


def now():
    return datetime.now(UTC).isoformat()


class IngestionRecords:
    """KnowledgeRepository的记录能力；engine由组合根注入。"""

    def node_start(self, task_id, node, label):
        identifier = str(uuid4())
        with self.engine.begin() as connection:
            self.assert_delivery(connection, task_id=task_id)
            attempts = (
                connection.execute(
                    select(ingestion_nodes.c.attempt).where(
                        ingestion_nodes.c.task_id == task_id,
                        ingestion_nodes.c.node == node,
                    )
                )
                .scalars()
                .all()
            )
            connection.execute(
                insert(ingestion_nodes).values(
                    id=identifier,
                    task_id=task_id,
                    node=node,
                    label=label,
                    attempt=max(attempts, default=0) + 1,
                    status="running",
                    started_at=now(),
                    summary={},
                    warnings=[],
                    artifacts=[],
                )
            )
        return identifier

    def node_finish(
        self,
        identifier,
        status,
        summary=None,
        warnings=None,
        artifacts=None,
        error=None,
    ):
        with self.engine.begin() as connection:
            task_id = connection.scalar(select(ingestion_nodes.c.task_id).where(
                ingestion_nodes.c.id == identifier,
            ))
            self.assert_delivery(connection, task_id=task_id)
            connection.execute(
                update(ingestion_nodes)
                .where(ingestion_nodes.c.id == identifier)
                .values(
                    status=status,
                    finished_at=now(),
                    summary=summary or {},
                    warnings=warnings or [],
                    artifacts=artifacts or [],
                    error=error,
                )
            )

    def node_history(self, task_id):
        with self.engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(ingestion_nodes)
                    .where(ingestion_nodes.c.task_id == task_id)
                    .order_by(ingestion_nodes.c.started_at, ingestion_nodes.c.attempt)
                ).mappings()
            ]

    def task_artifact(self, task_id, key):
        self.task(task_id)  # 不存在任务统一404。
        for node in self.node_history(task_id):
            for artifact in node["artifacts"]:
                if artifact["key"] == key:
                    return artifact
        raise AppError("该任务没有此中间产物", 404)

    def import_report(self, version_id, connection=None):
        query = select(ingestion_reports.c.report).where(
            ingestion_reports.c.version_id == version_id
        )
        if connection is not None:
            return connection.scalar(query)
        with self.engine.connect() as reader:
            return reader.scalar(query)

    def save_report(self, version_id, report):
        with self.engine.begin() as connection:
            self.assert_delivery(connection, version_id=version_id)
            if self.import_report(version_id, connection) is None:
                connection.execute(
                    insert(ingestion_reports).values(
                        version_id=version_id, report=report
                    )
                )
            else:
                connection.execute(
                    update(ingestion_reports)
                    .where(ingestion_reports.c.version_id == version_id)
                    .values(report=report)
                )

    def check_publication(self, row, reviewer_id, review, connection):
        report = self.import_report(row["id"], connection)
        if row["source_kind"] == "bundled_learning_summary":
            return  # 兼容原有内置摘要，仍保留来源类型声明。
        if report is not None and report.get("task_id"):
            from .knowledge_tables import ingestion_tasks

            status = connection.scalar(
                select(ingestion_tasks.c.status).where(
                    ingestion_tasks.c.id == report["task_id"]
                )
            )
            if status != "completed":
                raise AppError("导入任务尚未完整成功，不能发布本版本", 409)
        if report is not None and report["quality"]["blockers"]:
            raise AppError(
                "资料存在阻断问题，修正后重新导入："
                + "；".join(report["quality"]["blockers"]),
                409,
            )
        keys = (
            "source_checked",
            "content_checked",
            "assets_checked",
            "retrieval_checked",
            "warnings_acknowledged",
        )
        if (
            not review
            or any(review.get(key) is not True for key in keys)
            or not review.get("note", "").strip()
        ):
            raise AppError(
                "请完成来源、正文、图表、检索与警告核对，并填写审核意见", 409
            )
        review_record = {
            "reviewer_id": reviewer_id,
            "reviewed_at": now(),
            "checks": {key: True for key in keys},
            "note": review["note"].strip(),
        }
        if report is None:
            report = {
                "schema_version": 1,
                "legacy": True,
                "metadata": {},
                "topics": {},
                "index": {},
                "quality": {
                    "blockers": [],
                    "warnings": ["旧流程产物，仅补记人工审核，未伪造节点记录"],
                },
            }
            report["review"] = review_record
            connection.execute(
                insert(ingestion_reports).values(version_id=row["id"], report=report)
            )
        else:
            report = dict(report, review=review_record)
            connection.execute(
                update(ingestion_reports)
                .where(ingestion_reports.c.version_id == row["id"])
                .values(report=report)
            )
