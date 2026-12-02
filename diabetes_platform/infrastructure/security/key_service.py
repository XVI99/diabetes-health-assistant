"""Separate-process development key service. Has no MinIO credentials or documents.

Deploy under a separate OS identity/host for a real trust boundary. Its read-only
authorization database must be trusted; a database administrator can forge consent.
"""
# ruff: noqa: B008 - FastAPI dependency declarations.

import base64
import hmac
import os
from contextlib import asynccontextmanager
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Depends, FastAPI, Header
from fastapi.responses import JSONResponse
from sqlalchemy import (
    Column,
    LargeBinary,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    insert,
    select,
)
from sqlalchemy.exc import IntegrityError

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.private_files import (
    PrivateFileRepository,
)
from diabetes_platform.infrastructure.database.private_parsing import (
    PrivateParseRepository,
)
from diabetes_platform.infrastructure.security.file_cipher import file_aad


def create_key_app(personal_db, vault_db, master_key):
    if len(master_key) != 32:
        raise ValueError("密钥服务主密钥必须为32字节")
    # URI read-only mode: the key process cannot manufacture users or grants.
    identity_engine = create_engine(
        "sqlite:///file:" + personal_db.resolve().as_posix() + "?mode=ro&uri=true",
        connect_args={"check_same_thread": False},
    )
    repo = PrivateFileRepository(identity_engine)
    vault_db.parent.mkdir(parents=True, exist_ok=True)
    vault_engine = create_engine(
        "sqlite:///" + vault_db.resolve().as_posix(),
        connect_args={"check_same_thread": False},
    )
    meta = MetaData()
    keys = Table(
        "file_keys",
        meta,
        Column("file_id", String(36), primary_key=True),
        Column("owner_id", String(36), nullable=False),
        Column("wrapped_key", LargeBinary, nullable=False),
    )
    meta.create_all(vault_engine)
    wrapping_cipher = AESGCM(master_key)
    check = Table(
        "vault_check",
        meta,
        Column("id", String(8), primary_key=True),
        Column("value", LargeBinary, nullable=False),
    )
    meta.create_all(vault_engine)
    with vault_engine.begin() as connection:
        existing = connection.execute(
            select(check.c.value).where(check.c.id == "v1")
        ).scalar_one_or_none()
        if existing is None:
            nonce = os.urandom(12)
            connection.execute(
                insert(check).values(
                    id="v1",
                    value=nonce
                    + wrapping_cipher.encrypt(
                        nonce, b"private-vault-v1", b"vault-check"
                    ),
                )
            )
        else:
            try:
                wrapping_cipher.decrypt(existing[:12], existing[12:], b"vault-check")
            except InvalidTag:
                identity_engine.dispose()
                vault_engine.dispose()
                raise ValueError("密钥服务主密钥与现有密钥库不匹配，拒绝启动") from None

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            identity_engine.dispose()
            vault_engine.dispose()

    app = FastAPI(
        title="Private file key service",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def no_cache(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AppError)
    async def handle_error(request, error):
        return JSONResponse({"error": str(error)}, status_code=error.status)

    def principal(
        authorization: str = Header(default=""), x_csrf_token: str = Header(default="")
    ):
        if not authorization.startswith("Bearer "):
            raise AppError("缺少有效会话", 401)
        user = repo.principal(authorization[7:])
        if not hmac.compare_digest(user["csrf"], x_csrf_token):
            raise AppError("会话校验失败", 403)
        return user

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/keys/{file_id}/issue")
    def issue(file_id: UUID, user=Depends(principal)):
        file_id = str(file_id)
        row = repo.owner_file(user["id"], file_id)
        if row["state"] != "pending":
            raise AppError("只允许为新文件生成一次密钥", 409)
        key, nonce = AESGCM.generate_key(bit_length=256), os.urandom(12)
        wrapped = nonce + wrapping_cipher.encrypt(
            nonce, key, file_aad(user["id"], file_id)
        )
        try:
            with vault_engine.begin() as connection:
                connection.execute(
                    insert(keys).values(
                        file_id=file_id, owner_id=user["id"], wrapped_key=wrapped
                    )
                )
        except IntegrityError:
            raise AppError("该文件已有密钥，禁止覆盖", 409) from None
        return {"key": base64.b64encode(key).decode("ascii")}

    def unwrap(file_id, row):
        with vault_engine.connect() as connection:
            wrapped = connection.execute(
                select(keys.c.wrapped_key).where(
                    keys.c.file_id == file_id,
                    keys.c.owner_id == row["owner_id"],
                )
            ).scalar_one_or_none()
        if wrapped is None:
            raise AppError("文件密钥不存在", 409)
        try:
            return wrapping_cipher.decrypt(
                wrapped[:12], wrapped[12:], file_aad(row["owner_id"], file_id)
            )
        except InvalidTag:
            raise AppError("文件密钥完整性验证失败", 409) from None

    @app.post("/keys/{file_id}/parse")
    def parse_key(
        file_id: UUID, x_parse_consent: UUID = Header(), user=Depends(principal)
    ):
        file_id, consent_id = str(file_id), str(x_parse_consent)
        parsing = PrivateParseRepository(repo)
        parsing.authorize(user["id"], file_id, consent_id)
        key = unwrap(file_id, {"owner_id": user["id"]})
        parsing.authorize(user["id"], file_id, consent_id)
        return {"key": base64.b64encode(key).decode("ascii")}

    @app.post("/keys/{file_id}/read")
    def read(file_id: UUID, user=Depends(principal)):
        file_id = str(file_id)
        row = repo.access(user["id"], file_id)
        key = unwrap(file_id, row)
        # Recheck live grant after unwrap; no cached consent or master key in the app.
        repo.access(user["id"], file_id)
        return {"key": base64.b64encode(key).decode("ascii")}

    @app.post("/keys/{file_id}/destroy")
    def destroy(file_id: UUID, user=Depends(principal)):
        file_id = str(file_id)
        row = repo.owner_file(user["id"], file_id, include_deleted=True)
        if row["state"] != "deleted":
            raise AppError("须先撤销文件访问", 409)
        with vault_engine.begin() as connection:
            connection.execute(
                delete(keys).where(
                    keys.c.file_id == file_id, keys.c.owner_id == user["id"]
                )
            )
        return {"deleted": True}

    return app
