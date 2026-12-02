# 第3阶段实现；对应讲解见 doc/03 阶段教程。
import asyncio
import gc
import hashlib
import math
import os
import threading

import jieba
from qdrant_client import AsyncQdrantClient, models
from rank_bm25 import BM25Okapi

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.retrieval.bge_m3 import (
    validate_dense,
    validate_sparse,
)


def terms(text):
    return [word.strip().lower() for word in jieba.lcut(text) if word.strip()]


def lexical_search(chunks, question, limit=20):
    if not chunks:
        return []
    # 规范名称来自已保存的词表标注；保留原文，不把别名改写成医学结论。
    corpus = [
        terms(
            chunk["title"]
            + " "
            + chunk["text"]
            + " "
            + " ".join(term.get("canonical", "") for term in chunk.get("terms", []))
        )
        for chunk in chunks
    ]
    query = terms(question)
    scores = BM25Okapi(corpus).get_scores(query)
    rows = []
    for chunk, words, score in zip(chunks, corpus, scores):
        overlap = len(set(words) & set(query))
        if overlap:
            rows.append({"id": chunk["id"], "score": float(score), "overlap": overlap})
    rows.sort(key=lambda row: (row["score"], row["overlap"]), reverse=True)
    return rows[:limit]


class EmbeddingClient:
    def __init__(self, settings):
        self.settings = settings
        self.enabled = bool(settings.embedding_model)
        self.identity = hashlib.sha256(
            (settings.embedding_base_url + "|" + settings.embedding_model).encode()
        ).hexdigest()[:16]

    async def embed(self, texts):
        # QA already validated consent; this prevents a nested remote embedding call from bypassing it.
        from diabetes_platform.domain.health.model_consent import (
            ensure_scoped_permission,
        )

        ensure_scoped_permission(self.settings)
        if not self.enabled:
            raise AppError("真实Embedding尚未配置", 503)
        if not texts:
            return []
        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
        from litellm import aembedding

        response = await asyncio.wait_for(
            aembedding(
                model=self.settings.embedding_model,
                api_base=self.settings.embedding_base_url,
                api_key=self.settings.embedding_api_key,
                input=texts,
                timeout=getattr(self.settings, "embedding_request_timeout", 40),
                num_retries=0,
            ),
            timeout=getattr(self.settings, "embedding_total_timeout", 45),
        )
        data = response.data
        rows = sorted(data, key=lambda item: item["index"])
        if [item["index"] for item in rows] != list(range(len(texts))):
            raise AppError("Embedding返回数量或顺序错误", 502)
        vectors = [item["embedding"] for item in rows]
        dimension = len(vectors[0])
        if not dimension or any(
            len(v) != dimension or not all(math.isfinite(x) for x in v) or not any(v)
            for v in vectors
        ):
            raise AppError("Embedding返回非法或全零向量", 502)
        return vectors


class VectorIndex:
    def __init__(self, settings, embedder):
        self.embedder = embedder
        self.batch_size = getattr(settings, "embedding_batch_size", 32)
        self.hybrid = bool(getattr(embedder, "hybrid", False))
        self.client = (
            AsyncQdrantClient(url=settings.qdrant_url)
            if settings.qdrant_url
            else AsyncQdrantClient(location=":memory:")
        )
        self.collection = (
            "health_hybrid_" if self.hybrid else "health_"
        ) + embedder.identity
        self.ready = False
        self.dimension = 0
        self._initialization_lock = asyncio.Lock()

    @property
    def mode(self):
        if not self.embedder.enabled:
            return "lexical"
        return "bge_m3_hybrid" if self.hybrid else "dense"

    async def initialize(self, vectors):
        dimension = len(vectors[0])
        async with self._initialization_lock:
            if not await self.client.collection_exists(self.collection):
                parameters = models.VectorParams(
                    size=dimension, distance=models.Distance.COSINE
                )
                options = {"vectors_config": parameters}
                if self.hybrid:
                    options = {
                        "vectors_config": {"dense": parameters},
                        "sparse_vectors_config": {
                            "sparse": models.SparseVectorParams()
                        },
                    }
                await self.client.create_collection(self.collection, **options)
            else:
                info = await self.client.get_collection(self.collection)
                config = info.config.params.vectors
                if self.hybrid:
                    if (
                        not isinstance(config, dict)
                        or set(config) != {"dense"}
                        or "sparse" not in (info.config.params.sparse_vectors or {})
                    ):
                        raise AppError(
                            "现有索引不是BGE-M3双向量集合，请使用新模型索引", 409
                        )
                    stored_dimension = config["dense"].size
                else:
                    stored_dimension = (
                        config.size if not isinstance(config, dict) else None
                    )
                if stored_dimension != dimension:
                    raise AppError("向量维度与现有索引不一致，请使用新模型索引", 409)
            self.dimension, self.ready = dimension, True

    @staticmethod
    def _embedding_text(chunk):
        def labels(values):
            if isinstance(values, str):
                return values
            if isinstance(values, dict):
                values = list(values.values())
            result = []
            for value in values or []:
                if isinstance(value, dict):
                    value = (
                        value.get("canonical")
                        or value.get("canonical_name")
                        or value.get("name")
                        or value.get("label")
                        or ""
                    )
                if value:
                    result.append(str(value))
            return "、".join(result)

        parts = [
            ("文档", chunk.get("title", "")),
            ("章节", labels(chunk.get("section_path", []))),
            ("主题", labels(chunk.get("topics", []))),
            ("规范术语", labels(chunk.get("canonical_terms", chunk.get("terms", [])))),
            ("证据原文", chunk.get("text", "")),
        ]
        return "\n".join(f"{name}：{value}" for name, value in parts if value)

    async def embed_chunks(self, chunks):
        """Prepare only IDs and real vectors; keep evidence in the chunk contract."""
        if not self.embedder.enabled or not chunks:
            return []
        result, dimension = [], None
        for start in range(0, len(chunks), self.batch_size):
            batch = chunks[start : start + self.batch_size]
            texts = [self._embedding_text(item) for item in batch]
            if self.hybrid:
                rows = await self.embedder.embed_hybrid(texts)
            else:
                rows = [
                    {"dense": vector} for vector in await self.embedder.embed(texts)
                ]
            if len(rows) != len(batch):
                raise AppError("Embedding返回向量数量与切片数量不一致", 502)
            for item, row in zip(batch, rows):
                vector = validate_dense(row.get("dense"))
                if dimension is not None and len(vector) != dimension:
                    raise AppError("Embedding批次间稠密向量维度不一致", 502)
                dimension = len(vector)
                prepared = {"id": item["id"], "dense": vector}
                if self.hybrid:
                    prepared["sparse"] = validate_sparse(row.get("sparse"))
                result.append(prepared)
        return result

    def _stats(self, chunks, indexed=0):
        return {
            "mode": self.mode,
            "expected": len(chunks),
            "indexed": indexed,
            "lexical_chunks": len(chunks),
            "model": self.embedder.identity if self.embedder.enabled else "none",
            "dimension": self.dimension if self.embedder.enabled else 0,
        }

    async def write(self, chunks, prepared):
        """Validate first, upsert without dropping collections, verify every ID."""
        if not self.embedder.enabled:
            if prepared:
                raise AppError("未配置Embedding时不能写入向量数据", 409)
            return self._stats(chunks)
        if len(prepared) != len(chunks):
            raise AppError("待入库向量数量与切片数量不一致", 409)
        if not chunks:
            return self._stats(chunks)
        identities = [chunk["id"] for chunk in chunks]
        if (
            len(set(identities)) != len(identities)
            or [row.get("id") for row in prepared] != identities
        ):
            raise AppError("待入库向量ID与切片ID不一致或重复", 409)
        rows = []
        dimension = None
        for row in prepared:
            dense = validate_dense(row.get("dense"))
            if dimension is not None and len(dense) != dimension:
                raise AppError("待入库稠密向量维度不一致", 409)
            dimension = len(dense)
            if self.hybrid:
                sparse = validate_sparse(row.get("sparse"))
                vector = {
                    "dense": dense,
                    "sparse": models.SparseVector(
                        indices=sorted(sparse),
                        values=[sparse[key] for key in sorted(sparse)],
                    ),
                }
            else:
                vector = dense
            rows.append(vector)
        await self.initialize([prepared[0]["dense"]])
        indexed = 0
        for start in range(0, len(chunks), 32):
            batch = chunks[start : start + 32]
            points = [
                models.PointStruct(
                    id=item["id"],
                    vector=vector,
                    payload=self._payload(item),
                )
                for item, vector in zip(batch, rows[start : start + 32])
            ]
            await self.client.upsert(self.collection, points=points, wait=True)
            stored = await self.client.retrieve(
                self.collection,
                ids=[item["id"] for item in batch],
                with_payload=True,
                with_vectors=False,
            )
            actual = {str(point.id): point.payload for point in stored}
            if any(actual.get(item["id"]) != self._payload(item) for item in batch):
                raise AppError("向量入库确认失败：切片ID或版本记录不完整", 502)
            indexed += len(stored)
        return self._stats(chunks, indexed)

    async def index(self, chunks):
        return await self.write(chunks, await self.embed_chunks(chunks))

    @staticmethod
    def _payload(item):
        result = {"dataset": "health", "version": item["version"]}
        if item.get("metadata", {}).get("kind"):
            result["kind"] = item["metadata"]["kind"]
        return result

    async def search(self, text, limit=20, allowed_versions=None, kind=None):
        if not self.embedder.enabled or not self.ready:
            return []
        if allowed_versions is not None and not allowed_versions:
            return []
        filters = [
            models.FieldCondition(
                key="dataset", match=models.MatchValue(value="health")
            )
        ]
        if allowed_versions is not None:
            filters.append(
                models.FieldCondition(
                    key="version", match=models.MatchAny(any=sorted(allowed_versions))
                )
            )
        query_filter = models.Filter(must=filters)
        if kind is not None:
            filters.append(
                models.FieldCondition(key="kind", match=models.MatchValue(value=kind))
            )
            query_filter = models.Filter(must=filters)
        if not self.hybrid:
            vector = validate_dense(
                await self.embedder.embed_query(text)
                if hasattr(self.embedder, "embed_query")
                else (await self.embedder.embed([text]))[0]
            )
            result = await self.client.query_points(
                self.collection, query=vector, query_filter=query_filter, limit=limit
            )
            return [
                {"id": str(point.id), "score": point.score} for point in result.points
            ]
        queries = await self.embedder.embed_hybrid([text])
        if len(queries) != 1:
            raise AppError("BGE-M3查询向量数量错误", 502)
        dense, sparse = (
            validate_dense(queries[0].get("dense")),
            validate_sparse(queries[0].get("sparse")),
        )
        rankings = await asyncio.gather(
            self.client.query_points(
                self.collection,
                query=dense,
                using="dense",
                query_filter=query_filter,
                limit=limit,
            ),
            self.client.query_points(
                self.collection,
                query=models.SparseVector(
                    indices=sorted(sparse),
                    values=[sparse[key] for key in sorted(sparse)],
                ),
                using="sparse",
                query_filter=query_filter,
                limit=limit,
            ),
        )
        scores, routes, route_scores = {}, {}, {}
        for route, ranking in zip(("dense", "sparse"), rankings):
            for rank, point in enumerate(ranking.points, start=1):
                identifier = str(point.id)
                scores[identifier] = scores.get(identifier, 0.0) + 1 / (60 + rank)
                routes.setdefault(identifier, []).append(route)
                route_scores.setdefault(identifier, {})[route] = float(point.score)
        ordered = sorted(
            scores, key=lambda identifier: (-scores[identifier], identifier)
        )[:limit]
        return [
            {
                "id": identifier,
                "score": scores[identifier],
                "rrf_score": scores[identifier],
                "routes": routes[identifier],
                "route_scores": route_scores[identifier],
            }
            for identifier in ordered
        ]

    async def delete_version(self, version):
        """Remove only failed-version points; never clear another document's index."""
        if not self.embedder.enabled or not await self.client.collection_exists(
            self.collection
        ):
            return 0
        selector = models.Filter(
            must=[
                models.FieldCondition(
                    key="dataset", match=models.MatchValue(value="health")
                ),
                models.FieldCondition(
                    key="version", match=models.MatchValue(value=version)
                ),
            ]
        )
        count = await self.client.count(
            self.collection, count_filter=selector, exact=True
        )
        await self.client.delete(self.collection, points_selector=selector, wait=True)
        return count.count

    async def close(self):
        await self.client.close()


class BGEReranker:
    def __init__(self, model_name, settings=None):
        self.model_name = model_name
        self.model = None
        self.settings = settings
        self.lock = threading.Lock()

    async def rank(self, question, candidates):
        if not self.model_name or not candidates:
            return candidates
        scores = await asyncio.to_thread(self._predict, question, candidates)
        if len(scores) != len(candidates):
            raise AppError("重排结果数量错误", 502)
        paired = sorted(
            zip(candidates, scores), key=lambda row: float(row[1]), reverse=True
        )
        return [dict(item, rerank_score=float(score)) for item, score in paired]

    def _predict(self, question, candidates):
        # 锁包含加载、推理和释放；异步等待超时不能强行终止已经开始的CPU线程。
        with self.lock:
            import torch
            from sentence_transformers import CrossEncoder

            torch.set_num_threads(2)
            try:
                if self.model is None:
                    self.model = CrossEncoder(
                        self.model_name,
                        device="cpu",
                        max_length=getattr(self.settings, "rerank_max_length", 512),
                    )
                scores = self.model.predict(
                    [(question, item["text"]) for item in candidates],
                    batch_size=getattr(self.settings, "rerank_batch_size", 4),
                    activation_fn=torch.nn.Sigmoid(),
                    show_progress_bar=False,
                )
                if not all(
                    math.isfinite(float(score)) and 0 <= float(score) <= 1
                    for score in scores
                ):
                    raise AppError("重排返回非法相关性分数", 502)
                return scores
            finally:
                if not getattr(self.settings, "rerank_keep_loaded", False):
                    self.model = None
                    gc.collect()
