"""Real TEI HTTP inference, with a separate identity for each BGE revision."""

import asyncio
import hashlib
from urllib.parse import urlsplit

import httpx

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.retrieval.bge_m3 import validate_dense

MODELS = {
    "tei_base": (
        "BAAI/bge-base-zh-v1.5",
        768,
        "f03589ceff5aac7111bd60cfc7d497ca17ecac65",
    ),
    "tei_large": (
        "BAAI/bge-large-zh-v1.5",
        1024,
        "79e7739b6ab944e86d6171e44d24c997fc1e0116",
    ),
}
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


class TEIEmbedder:
    hybrid = False

    def __init__(self, base_url, profile, transport=None, *, timeout=45, batch_size=4):
        self.base_url = base_url.rstrip("/")
        self.model_id, self.dimension, self.revision = MODELS[profile]
        endpoint = urlsplit(self.base_url)
        if (
            endpoint.scheme not in {"http", "https"}
            or not endpoint.hostname
            or endpoint.username
            or endpoint.password
            or endpoint.query
            or endpoint.fragment
        ):
            raise ValueError("TEI需要无凭据的有效HTTP(S)服务地址")
        self.enabled = True
        self.batch_size = batch_size
        self.identity = (
            "tei_"
            + hashlib.sha256(
                (
                    self.model_id + "|" + self.revision + "|cls|l2|" + QUERY_PREFIX
                ).encode()
            ).hexdigest()[:20]
        )
        self.client = httpx.AsyncClient(
            timeout=timeout,
            trust_env=False,
            transport=transport,
            follow_redirects=False,
        )
        self._verified = False
        self._lock = asyncio.Lock()

    async def verify(self):
        async with self._lock:
            if self._verified:
                return
            response = await self.client.get(self.base_url + "/info")
            response.raise_for_status()
            info = response.json()
            expected_path = "/data/" + self.model_id.rsplit("/", 1)[-1]
            if info.get("model_id") not in {self.model_id, expected_path}:
                raise AppError("TEI实际加载的模型与所选方法不一致", 409)
            self._verified = True

    async def embed(self, texts):
        if not texts:
            return []
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise AppError("TEI输入必须是非空文本", 422)
        try:
            await self.verify()
            vectors = []
            for start in range(0, len(texts), self.batch_size):
                response = await self.client.post(
                    self.base_url + "/embed",
                    json={
                        "inputs": texts[start : start + self.batch_size],
                        "normalize": True,
                        "truncate": False,
                    },
                )
                if response.status_code in {400, 413, 422}:
                    raise AppError(
                        "TEI输入不合格或超过512-token上限，请缩短问题或元数据描述", 422
                    )
                response.raise_for_status()
                rows = response.json()
                if not isinstance(rows, list) or len(rows) != len(
                    texts[start : start + self.batch_size]
                ):
                    raise AppError("TEI返回的向量数量不一致", 502)
                for row in rows:
                    dense = validate_dense(row)
                    if len(dense) != self.dimension:
                        raise AppError("TEI模型维度不匹配，不能复用其他模型的索引", 409)
                    vectors.append(dense)
            return vectors
        except httpx.HTTPError as error:
            raise AppError("TEI推理服务不可用，请检查所选模型服务", 503) from error

    async def embed_query(self, text):
        return (await self.embed([QUERY_PREFIX + text]))[0]

    async def close(self):
        await self.client.aclose()
