"""No master key fallback: unavailable key service means no plaintext access."""

import base64

import httpx

from diabetes_platform.core.errors import AppError


class FileKeyClient:
    def __init__(self, url, *, transport=None):
        self.url = url
        self.transport = transport

    async def request(self, file_id, operation, token, csrf, *, consent_id=None):
        if not self.url:
            raise AppError("个人资料密钥服务未配置，禁止上传或解密", 503)
        try:
            async with httpx.AsyncClient(
                base_url=self.url,
                timeout=10,
                follow_redirects=False,
                trust_env=False,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    f"/keys/{file_id}/{operation}",
                    headers={
                        "Authorization": "Bearer " + token,
                        "X-CSRF-Token": csrf,
                        **({"X-Parse-Consent": consent_id} if consent_id else {}),
                    },
                )
        except httpx.HTTPError:
            raise AppError("个人资料密钥服务不可用", 503) from None
        if response.status_code != 200:
            status = (
                response.status_code
                if response.status_code in {401, 403, 404, 409}
                else 503
            )
            raise AppError("密钥服务拒绝访问或暂不可用", status)
        if operation == "destroy":
            return None
        try:
            key = base64.b64decode(response.json()["key"], validate=True)
            if len(key) != 32:
                raise ValueError
            return key
        except (ValueError, KeyError, TypeError):
            raise AppError("密钥服务响应无效", 503) from None
