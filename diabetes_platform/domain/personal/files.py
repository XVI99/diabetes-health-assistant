"""Owner/grantee downloads only. Personal files never enter public ingestion or LLM."""

import asyncio
import hashlib

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.security.file_cipher import (
    MAX_FILE_BYTES,
    decrypt_file,
    encrypt_file,
)


class PersonalFileService:
    def __init__(self, repository, blobs, keys):
        self.repo, self.blobs, self.keys = repository, blobs, keys
        self.parsing = None
        self.upload_lock = asyncio.Lock()

    async def upload(self, owner_id, token, csrf, content):
        async with self.upload_lock:
            return await self._upload(owner_id, token, csrf, content)

    async def _upload(self, owner_id, token, csrf, content):
        if not self.keys.url:
            raise AppError("请先配置独立密钥服务", 503)
        if not content or len(content) > MAX_FILE_BYTES:
            raise AppError("个人文件须为1字节至8MiB", 413)
        # Scope fingerprints to their owner; never reveal cross-user duplicates.
        digest = hashlib.sha256(owner_id.encode() + b"\x00" + content).hexdigest()
        duplicate = await asyncio.to_thread(self.repo.duplicate, owner_id, digest)
        if duplicate:
            await asyncio.to_thread(
                self.repo.audit, owner_id, duplicate["id"], "reuse_upload", "allowed"
            )
            return {**duplicate, "reused": True}
        # Do not run parsers/OCR or index private content as part of upload.
        if content.startswith(b"%PDF-"):
            media_type = "application/pdf"
        elif content.startswith(b"\x89PNG\r\n\x1a\n"):
            media_type = "image/png"
        elif content.startswith(b"\xff\xd8\xff"):
            media_type = "image/jpeg"
        else:
            try:
                text = content.decode("utf-8")
                if "\x00" in text:
                    raise ValueError
            except (UnicodeError, ValueError):
                raise AppError("仅接受PDF、PNG、JPEG或UTF-8文本", 422) from None
            media_type = "text/plain"
        row = await asyncio.to_thread(
            self.repo.create, owner_id, media_type, len(content)
        )
        try:
            key = await self.keys.request(row["id"], "issue", token, csrf)
            envelope = await asyncio.to_thread(
                encrypt_file, key, content, owner_id, row["id"]
            )
            await self.blobs.put(owner_id, row["id"], envelope)
            await asyncio.to_thread(self.repo.activate, owner_id, row["id"])
            await asyncio.to_thread(self.repo.fingerprint, owner_id, row["id"], digest)
        except Exception:
            await asyncio.to_thread(self.repo.mark_deleted, owner_id, row["id"])
            # Best effort cleanup: never reactivate a partial upload or fall back to plaintext.
            try:
                await self.keys.request(row["id"], "destroy", token, csrf)
                await self.blobs.delete(owner_id, row["id"])
            except AppError:
                pass
            raise
        await asyncio.to_thread(
            self.repo.audit, owner_id, row["id"], "upload", "allowed"
        )
        return {**row, "state": "active"}

    async def download(self, actor_id, file_id, token, csrf):
        try:
            row = await asyncio.to_thread(self.repo.access, actor_id, file_id)
            envelope = await self.blobs.get(row["owner_id"], file_id)
            key = await self.keys.request(file_id, "read", token, csrf)
            content = await asyncio.to_thread(
                decrypt_file, key, envelope, row["owner_id"], file_id
            )
            # A grant revoked during storage/crypto work is not accepted on return.
            await asyncio.to_thread(self.repo.access, actor_id, file_id)
        except AppError:
            await asyncio.to_thread(
                self.repo.audit, actor_id, file_id, "download", "denied"
            )
            raise
        await asyncio.to_thread(
            self.repo.audit, actor_id, file_id, "download", "allowed"
        )
        return row, content

    async def delete(self, owner_id, file_id, token, csrf):
        if self.parsing:
            await self.parsing.erase_file(owner_id, file_id)
        await asyncio.to_thread(self.repo.mark_deleted, owner_id, file_id)
        await self.keys.request(file_id, "destroy", token, csrf)
        await self.blobs.delete(owner_id, file_id)
        await asyncio.to_thread(self.repo.audit, owner_id, file_id, "delete", "allowed")

    async def erase(self, owner_id, token, csrf):
        for file_id in await asyncio.to_thread(self.repo.owned_ids, owner_id):
            await self.delete(owner_id, file_id, token, csrf)
