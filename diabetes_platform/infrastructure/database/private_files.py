"""File ownership, bounded grants and metadata-only audit. No report plaintext."""

import hashlib
import time
from uuid import uuid4

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    String,
    Table,
    insert,
    or_,
    select,
    update,
)

from diabetes_platform.core.errors import AppError

from .models import metadata, sessions, users

private_files = Table(
    "private_files",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("owner_id", ForeignKey("users.id"), nullable=False, index=True),
    Column("media_type", String(80), nullable=False),
    Column("size", Integer, nullable=False),
    Column("created_at", Integer, nullable=False),
    Column("state", String(16), nullable=False),
)
file_grants = Table(
    "private_file_grants",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("file_id", ForeignKey("private_files.id"), nullable=False, index=True),
    Column("owner_id", ForeignKey("users.id"), nullable=False),
    Column("recipient_id", ForeignKey("users.id"), nullable=False, index=True),
    Column("purpose", String(24), nullable=False),
    Column("created_at", Integer, nullable=False),
    Column("expires_at", Integer, nullable=False),
    Column("revoked_at", Integer),
)
file_audit = Table(
    "private_file_audit",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("file_id", String(36), nullable=False, index=True),
    Column("actor_id", String(36), nullable=False),
    Column("action", String(24), nullable=False),
    Column("outcome", String(16), nullable=False),
    Column("created_at", Integer, nullable=False),
)
file_fingerprints = Table(
    "private_file_fingerprints",
    metadata,
    Column("file_id", ForeignKey("private_files.id"), primary_key=True),
    Column("owner_id", String(36), nullable=False, index=True),
    Column("digest", String(64), nullable=False, index=True),
)


class PrivateFileRepository:
    def __init__(self, engine):
        self.engine = engine

    def duplicate(self, owner_id, digest):
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(private_files)
                    .join(
                        file_fingerprints,
                        file_fingerprints.c.file_id == private_files.c.id,
                    )
                    .where(
                        private_files.c.owner_id == owner_id,
                        private_files.c.state == "active",
                        file_fingerprints.c.owner_id == owner_id,
                        file_fingerprints.c.digest == digest,
                    )
                    .limit(1)
                )
                .mappings()
                .first()
            )
        return dict(row) if row else None

    def fingerprint(self, owner_id, file_id, digest):
        with self.engine.begin() as connection:
            connection.execute(
                insert(file_fingerprints).values(
                    file_id=file_id, owner_id=owner_id, digest=digest
                )
            )

    def principal(self, token):
        # Also used by the independently running key service, never trust caller user_id.
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(users.c.id, sessions.c.csrf)
                    .join(sessions, sessions.c.user_id == users.c.id)
                    .where(
                        sessions.c.token_hash
                        == hashlib.sha256(token.encode()).hexdigest(),
                        sessions.c.expires_at > int(time.time()),
                    )
                )
                .mappings()
                .first()
            )
        if not row:
            raise AppError("请重新登录", 401)
        return dict(row)

    def owner_file(self, owner_id, file_id, *, include_deleted=False):
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(private_files).where(
                        private_files.c.id == file_id,
                        private_files.c.owner_id == owner_id,
                    )
                )
                .mappings()
                .first()
            )
        if not row or (row["state"] == "deleted" and not include_deleted):
            raise AppError("个人文件不存在", 404)
        return dict(row)

    def access(self, actor_id, file_id):
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(private_files).where(
                        private_files.c.id == file_id,
                        private_files.c.state == "active",
                    )
                )
                .mappings()
                .first()
            )
            if row and row["owner_id"] != actor_id:
                grant = connection.execute(
                    select(file_grants.c.id).where(
                        file_grants.c.file_id == file_id,
                        file_grants.c.recipient_id == actor_id,
                        file_grants.c.owner_id == row["owner_id"],
                        file_grants.c.purpose == "view",
                        file_grants.c.revoked_at.is_(None),
                        file_grants.c.expires_at > int(time.time()),
                    )
                ).first()
                if not grant:
                    row = None
        if not row:
            raise AppError("文件不存在或未获得有效授权", 404)
        return dict(row)

    def create(self, owner_id, media_type, size):
        row = {
            "id": str(uuid4()),
            "owner_id": owner_id,
            "media_type": media_type,
            "size": size,
            "created_at": int(time.time()),
            "state": "pending",
        }
        with self.engine.begin() as connection:
            connection.execute(insert(private_files).values(**row))
        return row

    def activate(self, owner_id, file_id):
        with self.engine.begin() as connection:
            result = connection.execute(
                update(private_files)
                .where(
                    private_files.c.id == file_id,
                    private_files.c.owner_id == owner_id,
                    private_files.c.state == "pending",
                )
                .values(state="active")
            )
            if result.rowcount != 1:
                raise AppError("文件状态已变化", 409)

    def list_files(self, actor_id, limit=20, offset=0):
        now = int(time.time())
        allowed = select(file_grants.c.file_id).where(
            file_grants.c.recipient_id == actor_id,
            file_grants.c.purpose == "view",
            file_grants.c.revoked_at.is_(None),
            file_grants.c.expires_at > now,
        )
        with self.engine.connect() as connection:
            rows = (
                connection.execute(
                    select(private_files)
                    .where(
                        private_files.c.state == "active",
                        or_(
                            private_files.c.owner_id == actor_id,
                            private_files.c.id.in_(allowed),
                        ),
                    )
                    .order_by(private_files.c.created_at.desc(), private_files.c.id)
                    .limit(limit)
                    .offset(offset)
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]

    def grant(self, owner_id, file_id, username, minutes):
        row = self.owner_file(owner_id, file_id)
        if row["state"] != "active":
            raise AppError("文件尚未就绪", 409)
        with self.engine.begin() as connection:
            recipient = connection.execute(
                select(users.c.id).where(users.c.username == username)
            ).scalar_one_or_none()
            if recipient is None or recipient == owner_id:
                raise AppError("请选择其他有效账号", 422)
            # Renewal replaces old grants for this recipient/file, so revoking
            # the visible current grant cannot leave an older permission alive.
            connection.execute(
                update(file_grants)
                .where(
                    file_grants.c.file_id == file_id,
                    file_grants.c.recipient_id == recipient,
                    file_grants.c.revoked_at.is_(None),
                )
                .values(revoked_at=int(time.time()))
            )
            grant = {
                "id": str(uuid4()),
                "file_id": file_id,
                "owner_id": owner_id,
                "recipient_id": recipient,
                "purpose": "view",
                "created_at": int(time.time()),
                "expires_at": int(time.time()) + minutes * 60,
                "revoked_at": None,
            }
            connection.execute(insert(file_grants).values(**grant))
        self.audit(owner_id, file_id, "grant", "allowed")
        return grant

    def grants(self, owner_id, file_id):
        self.owner_file(owner_id, file_id)
        with self.engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(file_grants)
                    .where(file_grants.c.file_id == file_id)
                    .order_by(file_grants.c.created_at.desc())
                    .limit(100)
                ).mappings()
            ]

    def revoke(self, owner_id, file_id, grant_id):
        self.owner_file(owner_id, file_id)
        with self.engine.begin() as connection:
            result = connection.execute(
                update(file_grants)
                .where(
                    file_grants.c.id == grant_id,
                    file_grants.c.file_id == file_id,
                    file_grants.c.owner_id == owner_id,
                )
                .values(revoked_at=int(time.time()))
            )
            if result.rowcount != 1:
                raise AppError("授权记录不存在", 404)
        self.audit(owner_id, file_id, "revoke", "allowed")

    def mark_deleted(self, owner_id, file_id):
        self.owner_file(owner_id, file_id, include_deleted=True)
        with self.engine.begin() as connection:
            connection.execute(
                update(private_files)
                .where(
                    private_files.c.id == file_id,
                    private_files.c.owner_id == owner_id,
                )
                .values(state="deleted")
            )
            connection.execute(
                update(file_grants)
                .where(file_grants.c.file_id == file_id)
                .values(revoked_at=int(time.time()))
            )

    def owned_ids(self, owner_id):
        with self.engine.connect() as connection:
            return list(
                connection.execute(
                    select(private_files.c.id).where(
                        private_files.c.owner_id == owner_id,
                    )
                ).scalars()
            )

    def audit(self, actor_id, file_id, action, outcome):
        with self.engine.begin() as connection:
            connection.execute(
                insert(file_audit).values(
                    id=str(uuid4()),
                    file_id=file_id,
                    actor_id=actor_id,
                    action=action,
                    outcome=outcome,
                    created_at=int(time.time()),
                )
            )

    def audit_events(self, owner_id, file_id):
        self.owner_file(owner_id, file_id, include_deleted=True)
        with self.engine.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    select(file_audit)
                    .where(
                        file_audit.c.file_id == file_id,
                    )
                    .order_by(file_audit.c.created_at.desc(), file_audit.c.id)
                    .limit(100)
                ).mappings()
            ]
