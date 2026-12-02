# 第6阶段实现；对应讲解见 doc/06 阶段教程。
"""Reviewed graph claims remain authoritative in the relational store."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import JSON, Column, ForeignKey, String, Table, Text, insert, select, update

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.models import metadata

claims = Table(
    "graph_claims",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("version_id", ForeignKey("knowledge_versions.id"), nullable=False, index=True),
    Column("payload", JSON, nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("reviewer_id", String(36)),
    Column("review_note", Text),
)


class GraphRepository:
    def __init__(self, engine):
        self.engine = engine

    def create(self, payload):
        row = {
            "id": str(uuid4()),
            "version_id": payload["version_id"],
            "payload": payload,
            "status": "draft",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with self.engine.begin() as connection:
            connection.execute(insert(claims).values(**row))
        return row

    def get(self, identifier):
        with self.engine.connect() as connection:
            row = connection.execute(select(claims).where(claims.c.id == identifier)).mappings().first()
        if not row:
            raise AppError("关系候选不存在", 404)
        return dict(row)

    def list(self):
        with self.engine.connect() as connection:
            rows = connection.execute(select(claims).order_by(claims.c.created_at.desc()).limit(50)).mappings().all()
        return [dict(row) for row in rows]

    def set_status(self, identifier, status, reviewer):
        with self.engine.begin() as connection:
            row = connection.execute(select(claims).where(claims.c.id == identifier)).mappings().first()
            if not row:
                raise AppError("关系候选不存在", 404)
            if status == "published" and row["status"] == "retired":
                raise AppError("已停用关系不能直接重新发布，请建立新候选", 409)
            connection.execute(
                update(claims).where(claims.c.id == identifier).values(status=status, reviewer_id=reviewer)
            )

    def approved(self, identifiers):
        if not identifiers:
            return []
        with self.engine.connect() as connection:
            rows = (
                connection.execute(select(claims).where(claims.c.id.in_(identifiers), claims.c.status == "published"))
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]
