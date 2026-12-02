# 第6阶段实现；对应讲解见 doc/06 阶段教程。
"""Human-reviewed claims with literal source quotes, never co-occurrence-to-fact conversion."""

import asyncio

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.graph.identity import entity_id
from diabetes_platform.domain.knowledge.service import reciprocal_rank_fusion
from diabetes_platform.infrastructure.retrieval.managed import terms
from diabetes_platform.schemas.graph import GraphCandidate, GraphExtraction


class GraphService:
    def __init__(self, repository, knowledge_repo, adapter, gateway):
        self.repository, self.knowledge_repo, self.adapter, self.gateway = (
            repository,
            knowledge_repo,
            adapter,
            gateway,
        )

    def validate_source(self, candidate, published=False):
        version = self.knowledge_repo.version(str(candidate.version_id))
        chunk = next(
            (
                chunk
                for chunk in version["chunks"]
                if chunk["id"] == str(candidate.chunk_id)
            ),
            None,
        )
        if chunk is None or candidate.quote not in chunk["text"]:
            raise AppError("关系证据必须逐字来自指定版本的指定切片", 422)
        if published:
            active = {chunk["id"] for chunk in self.knowledge_repo.active_chunks()}
            if str(candidate.chunk_id) not in active:
                raise AppError("来源尚未发布、已被替换或已停用，关系不能发布", 409)
        return chunk

    async def create(self, candidate):
        await asyncio.to_thread(self.validate_source, candidate)
        return await asyncio.to_thread(
            self.repository.create, candidate.model_dump(mode="json")
        )

    async def extract(self, version_id):
        version = await asyncio.to_thread(self.knowledge_repo.version, version_id)
        sources = []
        budget = 12000
        for chunk in version["chunks"][:6]:
            if len(chunk["text"]) > budget:
                break
            sources.append(chunk)
            budget -= len(chunk["text"])
        value = await self.gateway.generate(
            "graph_extract",
            "只抽取有明确文本支持的关系候选，不将共现当关系",
            {},
            sources,
        )
        output = GraphExtraction.model_validate(value)
        candidates = [
            GraphCandidate.model_validate(
                {**item.model_dump(mode="json"), "version_id": version_id}
            )
            for item in output.candidates
        ]
        for candidate in candidates:
            await asyncio.to_thread(self.validate_source, candidate)
        return {
            "items": [await self.create(candidate) for candidate in candidates],
            "notice": "仅生成待审核候选，未自动发布；原文出现两个词不代表成立医学关系。",
        }

    async def publish(self, identifier, reviewer):
        record = await asyncio.to_thread(self.repository.get, identifier)
        if record["status"] == "retired":
            raise AppError("停用候选不能直接重发", 409)
        candidate = GraphCandidate.model_validate(record["payload"])
        await asyncio.to_thread(self.validate_source, candidate, True)
        await self.adapter.publish(record)
        # Relational approval is last; an orphan graph node cannot authorize an answer.
        await asyncio.to_thread(self.validate_source, candidate, True)
        await asyncio.to_thread(
            self.repository.set_status, identifier, "published", reviewer
        )
        return {"published": True}

    async def retire(self, identifier, reviewer):
        await asyncio.to_thread(
            self.repository.set_status, identifier, "retired", reviewer
        )
        try:
            await self.adapter.retire(identifier)
        except AppError:
            return {
                "retired": True,
                "graph_sync": "pending",
                "notice": "有效检索已停用，远端状态同步失败需运维核对。",
            }
        return {"retired": True, "graph_sync": "completed"}

    async def sources(self, question):
        if not self.adapter.enabled:
            raise AppError("Neo4j未配置，未执行图谱检索", 503)
        active = await asyncio.to_thread(self.knowledge_repo.active_chunks)
        identifiers = await self.adapter.search(
            [word for word in terms(question) if len(word) > 1],
            {chunk["version"] for chunk in active},
        )
        approved = await asyncio.to_thread(self.repository.approved, identifiers)
        current = {
            chunk["id"]: chunk
            for chunk in await asyncio.to_thread(self.knowledge_repo.active_chunks)
        }
        result = []
        for row in approved:
            payload = row["payload"]
            chunk = current.get(payload["chunk_id"])
            if chunk is None or payload["quote"] not in chunk["text"]:
                continue
            title = (
                payload["subject"]["name"]
                + " — "
                + payload["predicate"]
                + " — "
                + payload["object"]["name"]
            )
            result.append(
                {
                    "id": "graph:" + row["id"],
                    "claim_id": row["id"],
                    "title": title,
                    "text": title + "\n经审核的原文证据：" + payload["quote"],
                    "url": chunk["url"],
                    "page": chunk["page"],
                    "version": chunk["version"],
                    "source_chunk": chunk["id"],
                    "subject_id": entity_id(payload["subject"]),
                    "object_id": entity_id(payload["object"]),
                    "subject": payload["subject"],
                    "predicate": payload["predicate"],
                    "object": payload["object"],
                    "quote": payload["quote"],
                }
            )
        return result

    async def current(self, sources):
        valid_chunks = {
            chunk["id"]
            for chunk in await asyncio.to_thread(self.knowledge_repo.active_chunks)
        }
        valid_claims = {
            row["id"]
            for row in await asyncio.to_thread(
                self.repository.approved,
                [item["claim_id"] for item in sources if "claim_id" in item],
            )
        }
        return [
            item
            for item in sources
            if item.get("source_chunk", item["id"]) in valid_chunks
            and ("claim_id" not in item or item["claim_id"] in valid_claims)
        ]


class GraphAugmentedKnowledge:
    def __init__(self, text, graph, enabled):
        self.text, self.graph, self.enabled = text, graph, enabled

    async def retrieve(self, question, limit=3):
        if not self.enabled:
            return await self.text.retrieve(question, limit)
        text, graph = await asyncio.gather(
            self.text.retrieve(question, limit), self.graph.sources(question)
        )
        allowed = {item["id"]: item for item in text + graph}
        fused = reciprocal_rank_fusion(
            [
                [{"id": item["id"]} for item in text],
                [{"id": item["id"]} for item in graph],
            ],
            allowed,
        )
        return (await self.graph.current(fused))[:limit]

    async def search(self, question, limit=None, use_web=False, callback=None):
        result = await self.text.search(
            question, limit=limit, use_web=use_web, callback=callback
        )
        if not self.enabled:
            return result
        try:
            graph = await asyncio.wait_for(self.graph.sources(question), 15)
            text = result["sources"]
            allowed = {item["id"]: item for item in text + graph}
            result["sources"] = reciprocal_rank_fusion(
                [
                    [{"id": item["id"]} for item in text],
                    [{"id": item["id"]} for item in graph],
                ],
                allowed,
                limit=limit or 4,
            )
        except Exception:  # noqa: BLE001 - 插件/任务隔离边界，不向用户暴露外部异常内容
            result["retrieval"]["warnings"].append("图谱检索暂时不可用，保留文本资料")
        return result

    async def current(self, sources):
        text = [item for item in sources if "claim_id" not in item]
        graph = [item for item in sources if "claim_id" in item]
        return await self.text.current(text) + (
            await self.graph.current(graph) if graph else []
        )
