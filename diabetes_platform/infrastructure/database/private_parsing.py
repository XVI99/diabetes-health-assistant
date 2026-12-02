"""Purpose-specific consent and job metadata. Never store document text or passwords."""

import time
from uuid import uuid4

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    String,
    Table,
    insert,
    select,
    update,
)

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.models import metadata

parse_jobs = Table(
    "private_parse_jobs",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("file_id", ForeignKey("private_files.id"), nullable=False, index=True),
    Column("owner_id", String(36), nullable=False),
    Column("purpose", String(32), nullable=False),
    Column("created_at", Integer, nullable=False),
    Column("expires_at", Integer, nullable=False),
    Column("revoked_at", Integer),
    Column("status", String(24), nullable=False),
    Column("error_code", String(64)),
)


class PrivateParseRepository:
    def __init__(self, files):
        self.files, self.engine = files, files.engine

    def create(self, owner_id, file_id, minutes):
        row = self.files.owner_file(owner_id, file_id)
        if row["state"] != "active" or row["media_type"] != "application/pdf":
            raise AppError("仅可解析本人已就绪的PDF", 422)
        now = int(time.time())
        with self.engine.begin() as connection:
            running = connection.execute(
                select(parse_jobs.c.id)
                .where(
                    parse_jobs.c.owner_id == owner_id,
                    parse_jobs.c.status == "running",
                    parse_jobs.c.revoked_at.is_(None),
                    parse_jobs.c.expires_at > now,
                )
                .limit(2)
            ).all()
            if len(running) >= 2:
                raise AppError("同时最多处理两份个人PDF", 429)
            job = {
                "id": str(uuid4()),
                "file_id": file_id,
                "owner_id": owner_id,
                "purpose": "local_pdf_parse",
                "created_at": now,
                "expires_at": now + minutes * 60,
                "revoked_at": None,
                "status": "running",
                "error_code": None,
            }
            connection.execute(insert(parse_jobs).values(**job))
        return job

    def job(self, owner_id, file_id, job_id):
        self.files.owner_file(owner_id, file_id, include_deleted=True)
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(parse_jobs).where(
                        parse_jobs.c.id == job_id,
                        parse_jobs.c.file_id == file_id,
                        parse_jobs.c.owner_id == owner_id,
                    )
                )
                .mappings()
                .first()
            )
        if not row:
            raise AppError("解析任务不存在", 404)
        return dict(row)

    def authorize(self, owner_id, file_id, job_id):
        row = self.files.owner_file(owner_id, file_id)
        job = self.job(owner_id, file_id, job_id)
        if (
            row["state"] != "active"
            or job["purpose"] != "local_pdf_parse"
            or job["revoked_at"] is not None
            or job["expires_at"] <= int(time.time())
            or job["status"] not in {"running", "completed"}
        ):
            raise AppError("个人解析授权已撤销、过期或任务不可访问", 403)
        return job

    def list(self, owner_id, file_id, limit=50):
        self.files.owner_file(owner_id, file_id, include_deleted=True)
        with self.engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(parse_jobs)
                    .where(
                        parse_jobs.c.file_id == file_id,
                        parse_jobs.c.owner_id == owner_id,
                    )
                    .order_by(parse_jobs.c.created_at.desc(), parse_jobs.c.id)
                    .limit(limit)
                ).mappings()
            ]

    def finish(self, job_id, status, error_code=None):
        with self.engine.begin() as connection:
            return (
                connection.execute(
                    update(parse_jobs)
                    .where(
                        parse_jobs.c.id == job_id,
                        parse_jobs.c.status == "running",
                        parse_jobs.c.revoked_at.is_(None),
                        parse_jobs.c.expires_at > int(time.time())
                        if status == "completed"
                        else True,
                    )
                    .values(status=status, error_code=error_code)
                ).rowcount
                == 1
            )

    def revoke(self, owner_id, file_id, job_id):
        self.job(owner_id, file_id, job_id)
        with self.engine.begin() as connection:
            connection.execute(
                update(parse_jobs)
                .where(parse_jobs.c.id == job_id)
                .values(revoked_at=int(time.time()), status="canceled")
            )

    def recover(self):
        with self.engine.begin() as connection:
            connection.execute(
                update(parse_jobs)
                .where(parse_jobs.c.status == "running")
                .values(status="interrupted", error_code="process_restarted")
            )
