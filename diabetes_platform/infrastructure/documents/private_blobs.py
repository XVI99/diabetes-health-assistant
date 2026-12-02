"""Only encrypted bytes enter the private bucket; no public-store fallback."""

import asyncio
import io
from uuid import UUID

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.security.file_cipher import MAGIC, MAX_FILE_BYTES


class PrivateBlobStore:
    def __init__(self, settings):
        self.bucket = settings.minio_private_bucket
        self.root = settings.upload_dir / self.bucket
        self.remote = None
        self.storage_errors = (OSError,)
        if settings.minio_endpoint:
            from minio import Minio
            from minio.error import S3Error
            from urllib3.exceptions import HTTPError

            self.storage_errors += (S3Error, HTTPError)

            self.remote = Minio(
                settings.minio_endpoint,
                access_key=settings.minio_private_access_key
                or settings.minio_access_key,
                secret_key=settings.minio_private_secret_key
                or settings.minio_secret_key,
                secure=settings.minio_secure,
            )

    @staticmethod
    def object_key(owner_id, file_id):
        return f"{UUID(owner_id)}/{UUID(file_id)}.enc"

    async def put(self, owner_id, file_id, content):
        if not content.startswith(MAGIC) or len(content) > MAX_FILE_BYTES + 32:
            raise AppError("个人桶仅接受有效大小的加密对象", 422)
        key = self.object_key(owner_id, file_id)

        def upload():
            if self.remote:
                # Bucket/policy provisioning is explicit; do not silently change IAM here.
                self.remote.put_object(
                    self.bucket,
                    key,
                    io.BytesIO(content),
                    len(content),
                    content_type="application/octet-stream",
                )
            else:
                path = self.root / key
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as stream:
                    stream.write(content)

        try:
            await asyncio.to_thread(upload)
        except self.storage_errors:
            raise AppError("个人加密文件保存失败", 503) from None

    async def get(self, owner_id, file_id):
        key = self.object_key(owner_id, file_id)

        def download():
            if self.remote:
                response = self.remote.get_object(self.bucket, key)
                try:
                    return response.read(MAX_FILE_BYTES + 33)
                finally:
                    response.close()
                    response.release_conn()
            with (self.root / key).open("rb") as stream:
                return stream.read(MAX_FILE_BYTES + 33)

        try:
            data = await asyncio.to_thread(download)
        except self.storage_errors:
            raise AppError("个人加密文件暂不可用", 503) from None
        if len(data) > MAX_FILE_BYTES + 32:
            raise AppError("个人文件大小异常", 409)
        return data

    async def delete(self, owner_id, file_id):
        key = self.object_key(owner_id, file_id)

        def remove():
            if self.remote:
                self.remote.remove_object(self.bucket, key)
            else:
                (self.root / key).unlink(missing_ok=True)

        try:
            await asyncio.to_thread(remove)
        except self.storage_errors:
            raise AppError("文件访问已关闭，存储清理待重试", 503) from None
