"""Explicit owner consent, local PDF worker, encrypted private derived results."""
# ruff: noqa: BLE001 - Background job boundary stores safe error codes only.

import asyncio
import json
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.private_parsing import (
    PrivateParseRepository,
)
from diabetes_platform.infrastructure.security.file_cipher import (
    MAX_FILE_BYTES,
    decrypt_file,
    encrypt_file,
)


def artifact_key(parent_key, job_id):
    # Domain separation: derived result never reuses the original document key.
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"diabetes-private-pdf-result-v1:" + job_id.encode(),
    ).derive(parent_key)


class PersonalParsingService:
    def __init__(self, files, blobs, keys, pdf):
        self.repo = PrivateParseRepository(files)
        self.files, self.blobs, self.keys, self.pdf = files, blobs, keys, pdf
        self.active = {}
        self.lock = asyncio.Lock()

    async def start(self):
        await asyncio.to_thread(self.repo.recover)

    async def submit(self, owner_id, file_id, token, csrf, body):
        async with self.lock:
            job = await asyncio.to_thread(
                self.repo.create, owner_id, file_id, body.expires_in_minutes
            )
            task = asyncio.create_task(self._work(job, token, csrf, body))
            self.active[job["id"]] = task

            def completed(future):
                self.active.pop(job["id"], None)
                if not future.cancelled():
                    future.exception()  # Consume failures without plaintext logs.

            task.add_done_callback(completed)
        return job

    async def _key(self, job, token, csrf):
        await asyncio.to_thread(
            self.repo.authorize, job["owner_id"], job["file_id"], job["id"]
        )
        return await self.keys.request(
            job["file_id"], "parse", token, csrf, consent_id=job["id"]
        )

    async def _work(self, job, token, csrf, body):
        owner, file_id, job_id = job["owner_id"], job["file_id"], job["id"]
        saved = False
        try:
            async with asyncio.timeout(max(1, job["expires_at"] - time.time())):
                key = await self._key(job, token, csrf)
                envelope = await self.blobs.get(owner, file_id)
                content = decrypt_file(key, envelope, owner, file_id)
                result = await self.pdf.private_parse(
                    content,
                    {
                        "password": body.pdf_password,
                        "ocr_mode": body.ocr_mode,
                        "ocr_pages": body.ocr_pages,
                    },
                )
                # Validate session+consent again after CPU work; never cache decrypted keys.
                key = await self._key(job, token, csrf)
                encoded = json.dumps(
                    result, ensure_ascii=False, allow_nan=False
                ).encode()
                if len(encoded) > MAX_FILE_BYTES:
                    raise AppError("解析产物超过大小上限", 413)
                await self.blobs.put(
                    owner,
                    job_id,
                    encrypt_file(artifact_key(key, job_id), encoded, owner, job_id),
                )
                saved = True
                await self._key(job, token, csrf)
                finished = await asyncio.to_thread(
                    self.repo.finish, job_id, "completed"
                )
                if not finished:
                    await self.blobs.delete(owner, job_id)
                await asyncio.to_thread(
                    self.files.audit,
                    owner,
                    file_id,
                    "parse",
                    "allowed" if finished else "denied",
                )
        except asyncio.CancelledError:
            try:
                if saved:
                    await self.blobs.delete(owner, job_id)
            finally:
                await asyncio.to_thread(
                    self.repo.finish, job_id, "interrupted", "process_interrupted"
                )
            raise
        except Exception as error:
            cleanup_pending = False
            if saved:
                try:
                    await self.blobs.delete(owner, job_id)
                except AppError:
                    cleanup_pending = True
            code = getattr(error, "code", None) or (
                "consent_expired"
                if isinstance(error, TimeoutError)
                else "private_parse_failed"
            )
            if isinstance(error, AppError) and "完整性验证失败" in str(error):
                code = "encrypted_file_auth_failed"
            if cleanup_pending:
                code = "artifact_cleanup_pending"
            await asyncio.to_thread(self.repo.finish, job_id, "failed", code)
            await asyncio.to_thread(self.files.audit, owner, file_id, "parse", "denied")

    async def result(self, owner, file_id, job_id, token, csrf):
        job = await asyncio.to_thread(self.repo.authorize, owner, file_id, job_id)
        if job["status"] != "completed":
            raise AppError("解析尚未完成", 409)
        key = await self._key(job, token, csrf)
        envelope = await self.blobs.get(owner, job_id)
        content = decrypt_file(artifact_key(key, job_id), envelope, owner, job_id)
        await self._key(job, token, csrf)
        await asyncio.to_thread(
            self.files.audit, owner, file_id, "parse_result", "allowed"
        )
        return content

    async def revoke(self, owner, file_id, job_id):
        await asyncio.to_thread(self.repo.revoke, owner, file_id, job_id)
        task = self.active.get(job_id)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self.blobs.delete(owner, job_id)
        await asyncio.to_thread(
            self.files.audit, owner, file_id, "revoke_parse", "allowed"
        )

    async def erase_file(self, owner, file_id):
        for job in await asyncio.to_thread(self.repo.list, owner, file_id, None):
            await self.revoke(owner, file_id, job["id"])

    async def close(self):
        tasks = list(self.active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
