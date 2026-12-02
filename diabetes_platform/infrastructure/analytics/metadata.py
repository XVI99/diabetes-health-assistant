# 第4阶段实现；对应讲解见 doc/04 阶段教程。
"""SQL-backed metadata, ES dimension lookup and independent embedding indices."""

import asyncio
import json
import time
from uuid import NAMESPACE_URL, uuid5

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.analytics.metadata_contract import (
    catalog_hash,
    default_catalog,
    exact_dimension_matches,
)
from diabetes_platform.infrastructure.retrieval.managed import (
    VectorIndex,
    lexical_search,
    terms,
)
from diabetes_platform.infrastructure.retrieval.tei import TEIEmbedder

VERSION = "schema.health.v2"


class MetadataIndex:
    def __init__(self, settings, vectors, repository):
        self.settings, self.vectors, self.repository = settings, vectors, repository
        primary = "bge_m3" if vectors.hybrid else "api"
        self.providers = {primary: vectors}
        self.owned = []
        for profile in ("tei_base", "tei_large"):
            endpoint = getattr(settings, profile + "_url", "")
            if endpoint:
                embedder = TEIEmbedder(
                    endpoint,
                    profile,
                    timeout=settings.tei_timeout,
                    batch_size=settings.tei_batch_size,
                )
                index = VectorIndex(settings, embedder)
                self.providers[profile] = index
                self.owned.append((index, embedder))
        self.chunks, self.catalog = [], None
        self.version = VERSION + ":empty"
        self._refresh_lock = asyncio.Lock()
        self.query_catalog, self.query_version, self.workflow_chunks = None, "", []
        self._method_gates = {
            name: asyncio.Semaphore(1 if name == "bge_m3" else 3)
            for name in self.providers
        }
        self.es = None
        if settings.elasticsearch_url:
            from elasticsearch import AsyncElasticsearch

            self.es = AsyncElasticsearch(
                settings.elasticsearch_url,
                api_key=settings.elasticsearch_api_key or None,
                request_timeout=8,
                max_retries=0,
            )

    def _load_catalog(self):
        try:
            return self.repository.catalog()
        except AppError as error:
            # No snapshot must not disable personal health Q&A. A corrupted or
            # inconsistent catalog must never fall back silently.
            if error.status != 503:
                raise
            value = default_catalog()
            return {
                **value,
                "sha256": catalog_hash(value),
                "snapshot_sha": "not_imported",
                "origin": "bootstrap_not_imported",
            }

    @staticmethod
    def _chunks(catalog, version):
        entries = [("table:health_daily", "table", "health_daily", catalog["table"])]
        entries += [
            ("field:" + name, "field", name, definition)
            for name, definition in catalog["fields"].items()
        ]
        entries += [
            ("metric:" + name, "metric", name, definition)
            for name, definition in catalog["metrics"].items()
        ]
        entries += [
            (
                "value:" + item["field"] + ":" + item["value"],
                "dimension_value",
                item["value"],
                item,
            )
            for item in catalog["values"]
        ]
        chunks = []
        for key, kind, name, definition in entries:
            title = (
                {
                    "table": "业务表",
                    "field": "字段",
                    "metric": "指标",
                    "dimension_value": "维度取值",
                }[kind]
                + " "
                + str(definition.get("label") or name)
            )
            details = {"kind": kind, "name": name, **definition}
            chunks.append(
                {
                    "id": str(uuid5(NAMESPACE_URL, version + "|" + key)),
                    "version": version,
                    "title": title,
                    "text": json.dumps(details, ensure_ascii=False, sort_keys=True),
                    "url": "metadata:" + key,
                    "metadata": details,
                }
            )
        return chunks

    async def start(self):
        async with self._refresh_lock:
            catalog = await self._aload_catalog()
            try:
                query_catalog = await self.repository.aquery_catalog()
            except AppError as error:
                if error.status != 503:
                    raise
                query_catalog = None
            version = (
                VERSION
                + ":"
                + catalog["snapshot_sha"][:16]
                + ":"
                + catalog["sha256"][:16]
            )
            chunks = self._chunks(catalog, version)
            query_version = (
                "query.health.v1:"
                + query_catalog["snapshot_sha"][:16]
                + ":"
                + query_catalog["sha256"][:16]
                if query_catalog
                else ""
            )
            workflow_chunks = (
                self._workflow_chunks(query_catalog, query_version)
                if query_catalog
                else []
            )
            # Every model owns a distinct collection, even for equal dimensions.
            # CPU models are indexed sequentially to limit peak working memory.
            for index in self.providers.values():
                if index.embedder.enabled:
                    await index.index(chunks + workflow_chunks)
            if self.es is not None:
                if not await self.es.indices.exists(index=self.settings.metadata_index):
                    await self.es.indices.create(
                        index=self.settings.metadata_index,
                        settings={"number_of_shards": 1, "number_of_replicas": 0},
                        mappings={
                            "dynamic": "strict",
                            "properties": {
                                "snapshot": {"type": "keyword"},
                                "kind": {"type": "keyword"},
                                "field": {"type": "keyword"},
                                "value": {"type": "keyword"},
                                "aliases": {"type": "keyword"},
                                "search_text": {
                                    "type": "text",
                                    "analyzer": "whitespace",
                                },
                            },
                        },
                    )
                for item in chunks + workflow_chunks:
                    details = item["metadata"]
                    await self.es.index(
                        index=self.settings.metadata_index,
                        id=item["id"],
                        document={
                            "snapshot": item["version"],
                            "kind": details["kind"],
                            "field": details.get("field", ""),
                            "value": details.get("value", ""),
                            "aliases": details.get("aliases", []),
                            "search_text": " ".join(
                                terms(item["title"] + " " + item["text"])
                            ),
                        },
                    )
                await self.es.indices.refresh(index=self.settings.metadata_index)
            self.catalog, self.version, self.chunks = catalog, version, chunks
            self.query_catalog, self.query_version, self.workflow_chunks = (
                query_catalog,
                query_version,
                workflow_chunks,
            )

    async def ensure_current(self):
        current = await self._aload_catalog()
        if not self.catalog or any(
            current[key] != self.catalog[key] for key in ("sha256", "snapshot_sha")
        ):
            await self.start()

    async def _aload_catalog(self):
        try:
            return await self.repository.acatalog()
        except AppError as error:
            if error.status != 503:
                raise
            value = default_catalog()
            return {
                **value,
                "sha256": catalog_hash(value),
                "snapshot_sha": "not_imported",
                "origin": "bootstrap_not_imported",
            }

    @staticmethod
    def _workflow_chunks(catalog, version):
        entries = [("table", name, item) for name, item in catalog["tables"].items()]
        entries += [("field", name, item) for name, item in catalog["columns"].items()]
        entries += [("metric", name, item) for name, item in catalog["metrics"].items()]
        entries += [
            ("dimension_value", item["column"] + ":" + item["value"], item)
            for item in catalog["values"]
        ]
        return [
            {
                "id": str(uuid5(NAMESPACE_URL, version + "|" + kind + "|" + name)),
                "version": version,
                "title": str(item.get("label") or item.get("description") or name),
                "text": json.dumps(item, ensure_ascii=False, sort_keys=True),
                "url": "query-metadata:" + name,
                "metadata": {"kind": kind, "name": name, **item},
            }
            for kind, name, item in entries
        ]

    async def recall_kind(self, question, keywords, kind, method, warehouse=False):
        """Independent typed recall channels; CPU embeddings have bounded concurrency."""
        if method not in self.methods:
            raise AppError("所选元数据检索方法尚未配置或不可用", 503)
        version = self.query_version if warehouse else self.version
        all_items = self.workflow_chunks if warehouse else self.chunks
        pool = [item for item in all_items if item["metadata"]["kind"] == kind]
        allowed = {item["id"]: item for item in pool}
        selected = (
            [m for m in self.methods if m != "hybrid"]
            if method == "hybrid"
            else [method]
        )
        text = question + " " + " ".join(keywords[:8])
        scores, routes = {}, {}
        for route in selected:
            if route == "sql_exact":
                matched = exact_dimension_matches(question, self.catalog["values"])
                keys = {(row["field"], row["value"]) for row in matched}
                ranking = [
                    {"id": item["id"], "score": 1}
                    for item in pool
                    if (item["metadata"].get("field"), item["metadata"].get("value"))
                    in keys
                ]
            elif route == "bm25":
                ranking = await asyncio.to_thread(lexical_search, pool, text)
            elif route == "elasticsearch":
                result = await self.es.search(
                    index=self.settings.metadata_index,
                    query={
                        "bool": {
                            "filter": [
                                {"term": {"snapshot": version}},
                                {"term": {"kind": kind}},
                            ],
                            "must": [
                                {
                                    "match": {
                                        "search_text": {
                                            "query": " ".join(terms(text)),
                                            "fuzziness": "AUTO",
                                        }
                                    }
                                }
                            ],
                        }
                    },
                    size=20,
                )
                ranking = [
                    {"id": row["_id"], "score": row["_score"]}
                    for row in result["hits"]["hits"]
                ]
            else:
                async with self._method_gates[route]:
                    ranking = await self.providers[route].search(
                        text, allowed_versions={version}, kind=kind
                    )
            seen = set()
            for rank, row in enumerate(ranking, 1):
                key = row["id"]
                if key not in allowed or key in seen:
                    continue
                seen.add(key)
                scores[key] = scores.get(key, 0) + 1 / (
                    self.settings.retrieval_rrf_k + rank
                )
                routes.setdefault(key, []).append(route)
        if version != (self.query_version if warehouse else self.version):
            raise AppError("并行召回期间元数据已更新，请重试", 409)
        return [
            {**allowed[key], "routes": routes[key], "rrf_score": scores[key]}
            for key in sorted(scores, key=lambda key: (-scores[key], key))[:20]
        ]

    @property
    def methods(self):
        return [
            "sql_exact",
            "bm25",
            *(["elasticsearch"] if self.es is not None else []),
            *[name for name, index in self.providers.items() if index.embedder.enabled],
            "hybrid",
        ]

    async def _ranking(self, question, method):
        if method == "sql_exact":
            matched = exact_dimension_matches(question, self.catalog["values"])
            keys = {(item["field"], item["value"]) for item in matched}
            return [
                {"id": item["id"], "score": 1.0}
                for item in self.chunks
                if (item["metadata"].get("field"), item["metadata"].get("value"))
                in keys
            ]
        if method == "bm25":
            return await asyncio.to_thread(lexical_search, self.chunks, question)
        if method == "elasticsearch":
            result = await self.es.search(
                index=self.settings.metadata_index,
                query={
                    "bool": {
                        "filter": [{"term": {"snapshot": self.version}}],
                        "must": [
                            {
                                "match": {
                                    "search_text": {
                                        "query": " ".join(terms(question)),
                                        "fuzziness": "AUTO",
                                    }
                                }
                            }
                        ],
                    }
                },
                size=20,
            )
            return [
                {"id": hit["_id"], "score": float(hit["_score"] or 0)}
                for hit in result["hits"]["hits"]
            ]
        return await self.providers[method].search(
            question, allowed_versions={self.version}
        )

    async def recall(self, question, method="hybrid"):
        await self.ensure_current()
        async with self._refresh_lock:
            return await self._recall(question, method)

    async def _recall(self, question, method):
        if method not in self.methods:
            raise AppError("所选元数据检索方法尚未配置或不可用", 503)
        selected = (
            [name for name in self.methods if name != "hybrid"]
            if method == "hybrid"
            else [method]
        )
        scores, routes, raw_scores = {}, {}, {}
        allowed = {item["id"]: item for item in self.chunks}
        try:
            for route in selected:
                ranking = await self._ranking(question, route)
                seen = set()
                for rank, row in enumerate(ranking, 1):
                    identifier = row["id"]
                    if identifier not in allowed or identifier in seen:
                        continue
                    seen.add(identifier)
                    scores[identifier] = scores.get(identifier, 0) + 1 / (60 + rank)
                    routes.setdefault(identifier, []).append(route)
                    raw_scores.setdefault(identifier, {})[route] = row.get("score")
        except AppError:
            raise
        except Exception as error:
            raise AppError(
                "所选元数据检索服务暂时不可用，未冒充检索成功", 503
            ) from error
        ordered = sorted(scores, key=lambda key: (-scores[key], key))[:20]
        return [
            {
                **allowed[key],
                "rrf_score": scores[key],
                "routes": routes[key],
                "route_scores": raw_scores[key],
            }
            for key in ordered
        ]

    def align(self, question, explicit, strict=True):
        matches = exact_dimension_matches(question, self.catalog["values"])
        negated = [row for row in matches if row.get("negated")]
        if strict and negated:
            raise AppError(
                "问题含否定或排除条件，当前仅支持等值筛选；请明确改写后查询", 422
            )
        matches = [row for row in matches if not row.get("negated")]
        selected, decisions, ambiguous = {}, [], []
        for field in ("channel", "age_band"):
            valid = {
                row["value"] for row in self.catalog["values"] if row["field"] == field
            }
            value = explicit.get(field)
            if value is not None:
                if value not in valid:
                    raise AppError("筛选值不在已审核维度目录中", 422)
                selected[field] = value
                decisions.append(
                    {
                        "field": field,
                        "value": value,
                        "method": "explicit_confirmed",
                        "matched_aliases": [],
                    }
                )
                continue
            candidates = [row for row in matches if row["field"] == field]
            if len(candidates) > 1:
                if strict:
                    raise AppError(
                        "问题匹配到多个" + field + "取值，请明确选择筛选条件后查询", 422
                    )
                ambiguous.append(
                    {"field": field, "values": [row["value"] for row in candidates]}
                )
                continue
            if candidates:
                selected[field] = candidates[0]["value"]
                decisions.append(candidates[0])
        return {
            "selected": selected,
            "decisions": decisions,
            "ambiguous": ambiguous,
            "notice": "问题含否定或排除条件，当前仅支持等值筛选；请明确改写后查询。"
            if negated
            else "仅自动采用目录中的唯一精确值或已审核别名；语义候选需确认，未把相似度当作事实。",
        }

    async def inspect(self, question, method="hybrid"):
        started = time.perf_counter()
        items = await self.recall(question, method)
        return {
            "method": method,
            "milliseconds": round((time.perf_counter() - started) * 1000, 2),
            "catalog_origin": self.catalog["origin"],
            "catalog_sha": self.catalog["sha256"],
            "snapshot": self.version,
            "items": items,
            "alignment": self.align(question, {}, strict=False),
            "available_methods": self.methods,
        }

    async def compare(self, question):
        await self.ensure_current()
        snapshot = self.version
        reports = []
        for method in self.methods:
            try:
                result = await self.inspect(question, method)
                if result["snapshot"] != snapshot:
                    raise AppError("目录在方法对照期间更新，请重新执行对照", 409)
                reports.append({"status": "completed", **result})
            except AppError as error:
                if error.status == 409:
                    raise
                reports.append(
                    {"method": method, "status": "unavailable", "message": str(error)}
                )
        return {
            "question": question,
            "methods": reports,
            "notice": "同一问题、同一目录快照；分别展示实际命中和耗时，不以不同方法的原始分数直接比较质量。",
        }

    async def close(self):
        if self.es is not None:
            await self.es.close()
        for index, embedder in self.owned:
            await index.close()
            await embedder.close()
