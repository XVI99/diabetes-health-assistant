# 第3阶段实现；对应讲解见 doc/03 阶段教程。
"""Version-filtered retrieval graph; stale vector points never authorize evidence."""

import asyncio
import math
import time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from diabetes_platform.domain.health.events import publish
from diabetes_platform.infrastructure.observability import (
    NO_OBSERVABILITY,
    annotate,
    traced,
)


class RetrievalState(TypedDict, total=False):
    question: str
    chunks: list[dict]
    hypothesis: str | None
    rankings: list[list[dict]]
    sources: list[dict]
    candidates: list[dict]
    report: dict
    callback: object
    use_web: bool
    limit: int


def reciprocal_rank_fusion(rankings, allowed, *, k=60, limit=20):
    scores = {}
    for ranking in rankings:
        seen = set()
        for position, item in enumerate(ranking, 1):
            identifier = item["id"]
            if identifier in allowed and identifier not in seen:
                scores[identifier] = scores.get(identifier, 0) + 1 / (k + position)
                seen.add(identifier)
    identifiers = sorted(
        scores, key=lambda identifier: (-scores[identifier], identifier)
    )
    return [
        dict(allowed[identifier], rrf_score=scores[identifier])
        for identifier in identifiers[:limit]
    ]


def dynamic_top_k(candidates, settings, limit=None):
    upper = min(
        limit or getattr(settings, "rerank_max_top_k", 4),
        getattr(settings, "rerank_max_top_k", 4),
    )
    if not candidates or not all("rerank_score" in item for item in candidates):
        return candidates[:upper]
    floor = getattr(settings, "rerank_min_score", 0.05)
    qualified = [
        item
        for item in candidates
        if math.isfinite(item["rerank_score"]) and item["rerank_score"] >= floor
    ]
    qualified.sort(key=lambda item: item["rerank_score"], reverse=True)
    upper = min(upper, len(qualified))
    lower = min(getattr(settings, "rerank_min_top_k", 1), upper)
    for index in range(max(0, lower - 1), upper - 1):
        current, following = (
            qualified[index]["rerank_score"],
            qualified[index + 1]["rerank_score"],
        )
        gap = current - following
        if gap >= getattr(settings, "rerank_gap_abs", 0.25) or gap / max(
            abs(current), 1e-6
        ) >= getattr(settings, "rerank_gap_ratio", 0.5):
            return qualified[: index + 1]
    return qualified[:upper]


class ReviewedKnowledge:
    def __init__(
        self, repository, vectors, reranker, gateway, settings, lexical, web_search=None
    ):
        self.repository, self.vectors, self.reranker = repository, vectors, reranker
        self.gateway, self.settings, self.lexical = gateway, settings, lexical
        self.web_search = web_search
        self.observer = NO_OBSERVABILITY
        graph = StateGraph(RetrievalState)
        graph.add_node("query_enhancement", self.enhance)
        graph.add_node("parallel_retrieval", self.recall)
        graph.add_node("rrf_fusion", self.fuse)
        graph.add_node("rerank", self.rerank)
        graph.add_node("select_evidence", self.select)
        graph.add_edge(START, "query_enhancement")
        graph.add_edge("query_enhancement", "parallel_retrieval")
        graph.add_edge("parallel_retrieval", "rrf_fusion")
        graph.add_edge("rrf_fusion", "rerank")
        graph.add_edge("rerank", "select_evidence")
        graph.add_edge("select_evidence", END)
        self.graph = graph.compile()

    @traced("retrieval.enhance")
    async def enhance(self, state):
        await publish(
            state.get("callback"),
            "progress",
            {"node": "query_enhancement", "status": "completed"},
        )
        return {"report": {"routes": [], "warnings": []}}

    async def _hyde(self, question, versions):
        value = await self.gateway.generate("hyde", question, {}, [])
        return await self.vectors.search(
            question + "\n" + value["hypothesis"], allowed_versions=versions
        )

    @traced("retrieval.recall")
    async def recall(self, state):
        chunks = state["chunks"]
        versions = {chunk["version"] for chunk in chunks}

        async def safe(name, operation):
            started = time.monotonic()
            await publish(
                state.get("callback"), "progress", {"node": name, "status": "running"}
            )
            try:
                with self.observer.span("retrieval.route." + name) as observation:
                    rows = await asyncio.wait_for(
                        operation(), getattr(self.settings, "route_timeout_seconds", 60)
                    )
                    observation.update(status="completed", count=len(rows))
                detail = {"name": name, "status": "completed", "count": len(rows)}
            except Exception:  # noqa: BLE001 - 插件/任务隔离边界，不向用户暴露外部异常内容
                rows = []
                detail = {
                    "name": name,
                    "status": "failed",
                    "count": 0,
                    "message": "该检索通道不可用，已使用其他可用通道",
                }
                if name == "mcp_web_search":
                    detail["message"] = (
                        "联网搜索未完成，已保留本地资料；请核对百炼MCP服务开通、授权与网络状态"
                    )
            detail["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            await publish(state.get("callback"), "progress", {"node": name, **detail})
            return rows, detail

        operations = [
            (
                "bm25",
                lambda: asyncio.to_thread(self.lexical, chunks, state["question"]),
            ),
            (
                "vector",
                lambda: self.vectors.search(
                    state["question"], allowed_versions=versions
                ),
            ),
        ]
        if self.settings.hyde_enabled and self.settings.mode == "live":
            operations.append(("hyde", lambda: self._hyde(state["question"], versions)))
        if state.get("use_web") and self.web_search is not None:
            operations.append(
                ("mcp_web_search", lambda: self.web_search.search(state["question"]))
            )
        results = await asyncio.gather(
            *(safe(name, operation) for name, operation in operations)
        )
        report = {
            "routes": [detail for _, detail in results],
            "warnings": [
                detail["message"]
                for _, detail in results
                if detail["status"] == "failed"
            ],
        }
        if not self.settings.hyde_enabled:
            report["routes"].append({"name": "hyde", "status": "disabled", "count": 0})
        return {"rankings": [rows for rows, _ in results], "report": report}

    @traced("retrieval.fuse")
    async def fuse(self, state):
        allowed = {chunk["id"]: chunk for chunk in state["chunks"]}
        # Web结果只来自经过域名过滤的适配器，永不冒充已审核的本地版本。
        for ranking in state["rankings"]:
            for item in ranking:
                if item.get("source_type") == "web":
                    allowed[item["id"]] = item
        candidates = reciprocal_rank_fusion(
            state["rankings"],
            allowed,
            k=getattr(self.settings, "retrieval_rrf_k", 60),
            limit=getattr(self.settings, "retrieval_candidate_limit", 20),
        )
        await publish(
            state.get("callback"),
            "progress",
            {"node": "rrf_fusion", "status": "completed", "count": len(candidates)},
        )
        return {"candidates": candidates}

    @traced("retrieval.rerank")
    async def rerank(self, state):
        report = dict(state.get("report", {"routes": [], "warnings": []}))
        await publish(
            state.get("callback"), "progress", {"node": "rerank", "status": "running"}
        )
        try:
            ranked = await asyncio.wait_for(
                self.reranker.rank(state["question"], state["candidates"]),
                getattr(self.settings, "rerank_timeout_seconds", 60),
            )
            report["rerank"] = (
                "completed" if ranked and "rerank_score" in ranked[0] else "disabled"
            )
        except Exception:  # noqa: BLE001 - 插件/任务隔离边界，不向用户暴露外部异常内容
            ranked = state["candidates"]
            report["rerank"] = "failed"
            report["warnings"] = [*report["warnings"], "重排暂时不可用，保留融合排序"]
        await publish(
            state.get("callback"),
            "progress",
            {"node": "rerank", "status": report["rerank"]},
        )
        annotate(rerank=report["rerank"], warning_count=len(report["warnings"]))
        return {"candidates": ranked, "report": report}

    @traced("retrieval.select")
    async def select(self, state):
        ranked = dynamic_top_k(state["candidates"], self.settings, state.get("limit"))
        await publish(
            state.get("callback"),
            "progress",
            {"node": "select_evidence", "status": "completed", "count": len(ranked)},
        )
        return {
            "sources": [
                dict(item, retrieved_text=item["text"], text=item["parent_text"])
                if item.get("strategy") == "small_to_big"
                else item
                for item in ranked
            ]
        }

    async def finish(self, state):
        state = {**state, **await self.fuse(state)}
        state.update(await self.rerank(state))
        return await self.select(state)

    async def retrieve(self, question, limit=3):
        return (await self.search(question, limit=limit))["sources"]

    async def current(self, sources):
        active = {
            item["id"]
            for item in await asyncio.to_thread(self.repository.active_chunks)
        }
        return [
            item
            for item in sources
            if item["id"] in active or item.get("source_type") == "web"
        ]

    @traced("retrieval.search")
    async def search(self, question, limit=None, use_web=False, callback=None):
        chunks = await asyncio.to_thread(self.repository.active_chunks)
        result = await self.graph.ainvoke(
            {
                "question": question,
                "chunks": chunks,
                "use_web": use_web,
                "callback": callback,
                "limit": limit,
            }
        )
        # Re-read publication state after remote calls, so a retired version cannot return.
        current = {
            chunk["id"]
            for chunk in await asyncio.to_thread(self.repository.active_chunks)
        }
        sources = [
            item
            for item in result["sources"]
            if item["id"] in current or item.get("source_type") == "web"
        ]
        return {"sources": sources, "retrieval": result["report"]}
