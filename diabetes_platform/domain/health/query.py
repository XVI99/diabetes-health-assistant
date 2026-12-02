"""Shared health QA graph for ordinary HTTP, SSE and saved personal conversations."""

import asyncio
import inspect
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from diabetes_platform.core.errors import AppError, ModelOverloaded, ModelUnavailable
from diabetes_platform.domain.health.concepts import BY_ID, REFERENCE, understand
from diabetes_platform.domain.health.events import publish
from diabetes_platform.domain.health.features import describe_features
from diabetes_platform.domain.health.rewriting import rewrite_verdict
from diabetes_platform.infrastructure.observability import annotate, traced


class QueryState(TypedDict, total=False):
    question: str
    history: list
    features: dict | None
    saved_prediction: dict | None
    concept_id: str | None
    use_web: bool
    callback: object
    resolution: dict
    sources: list
    retrieval: dict
    context: dict
    result: dict
    personal_context: dict
    allow_retrieval_retry: bool


class HealthQueryWorkflow:
    def __init__(self, health):
        self.health = health
        graph = StateGraph(QueryState)
        graph.add_node("understand_question", self.resolve)
        graph.add_node("retrieve_evidence", self.retrieve)
        graph.add_node("prepare_context", self.prepare)
        graph.add_node("generate_answer", self.generate)
        graph.add_edge(START, "understand_question")
        graph.add_conditional_edges(
            "understand_question",
            lambda state: bool(state.get("result")),
            {True: END, False: "retrieve_evidence"},
        )
        graph.add_conditional_edges(
            "retrieve_evidence",
            lambda state: bool(state.get("result")),
            {True: END, False: "prepare_context"},
        )
        graph.add_edge("prepare_context", "generate_answer")
        graph.add_edge("generate_answer", END)
        self.graph = graph.compile()

    @traced("qa.resolve")
    async def resolve(self, state):
        resolution = understand(
            state["question"], state.get("history"), state.get("concept_id")
        )
        await publish(
            state.get("callback"),
            "progress",
            {
                "node": "understand_question",
                "status": "completed",
                "resolution": resolution,
            },
        )
        if resolution["status"] == "needs_clarification":
            return {
                "resolution": resolution,
                "result": {
                    "status": "needs_clarification",
                    "answer": "请先选择您指的是哪项健康概念，也可以补充完整问题。",
                    "evidence": [],
                    "clarification_options": resolution["options"],
                    "query": resolution,
                },
            }
        if (
            state.get("history")
            and REFERENCE.search(state["question"])
            and resolution["concepts"]
            and self.health.mode == "live"
        ):
            try:
                value = await self.health.gateway.generate(
                    "qa_rewrite",
                    state["question"],
                    {
                        "history": state["history"],
                        "confirmed_concepts": [
                            BY_ID[key]["label"] for key in resolution["concepts"]
                        ],
                    },
                    [],
                )
                # 模型重写只允许使用已确认对象，不让其自动补充未提供的个人检验数值。
                rewritten = value["rewritten_question"]
                verdict = rewrite_verdict(
                    state["question"], state["history"], rewritten,
                    resolution["concepts"],
                )
                resolution["rewrite_check"] = verdict
                if verdict["accepted"]:
                    resolution["rewritten_question"] = (
                        rewritten
                        + "；本次明确讨论："
                        + "、".join(
                            BY_ID[key]["label"] for key in resolution["concepts"]
                        )
                    )
                else:
                    resolution["rewrite_status"] = (
                        "rule_fallback_unconfirmed_numbers"
                        if "introduced_number" in verdict["reasons"]
                        else "rule_fallback_constraint_change"
                    )
            except Exception:  # noqa: BLE001 - 插件/任务隔离边界，不向用户暴露外部异常内容
                resolution["rewrite_status"] = "rule_fallback"
        return {"resolution": resolution}

    @traced("qa.retrieve")
    async def retrieve(self, state):
        question = state["resolution"]["rewritten_question"]
        try:
            if hasattr(self.health.knowledge, "search"):
                result = await self.health.knowledge.search(
                    question,
                    use_web=state.get("use_web", False),
                    callback=state.get("callback"),
                )
            else:
                result = {
                    "sources": await self.health.knowledge.retrieve(question),
                    "retrieval": {"routes": [], "warnings": []},
                }
        except Exception:  # noqa: BLE001 - 插件/任务隔离边界，不向用户暴露外部异常内容
            result = {
                "sources": [],
                "retrieval": {"routes": [], "warnings": ["知识检索暂时不可用"]},
            }
        if not result["sources"] and state.get("allow_retrieval_retry"):
            labels = [
                BY_ID[key]["label"]
                for key in state["resolution"].get("concepts", [])
                if key in BY_ID
            ]
            fallback = " ".join(labels) + " 糖尿病 健康管理 科普"
            await publish(
                state.get("callback"),
                "progress",
                {"node": "retry_knowledge", "status": "running"},
            )
            try:
                retry = await self.health.knowledge.search(
                    fallback, use_web=False, callback=state.get("callback")
                )
                retry["retrieval"]["bounded_retry"] = {
                    "attempts": 1,
                    "strategy": "confirmed_concepts",
                }
                result = retry
            except Exception:  # noqa: BLE001 - One retry only; preserve the controlled failure.
                result["retrieval"]["warnings"].append("概念检索补充失败；未继续重试")
        if not result["sources"]:
            return {
                **result,
                "result": {
                    "status": "insufficient_evidence",
                    "answer": "现有资料没有找到足够依据，请补充问题或资料。",
                    "evidence": [],
                    "query": state["resolution"],
                    "retrieval": result["retrieval"],
                },
            }
        return result

    @traced("qa.prepare")
    async def prepare(self, state):
        context = {"history": state.get("history") or []}
        # Backend-created fields only; neither request bodies nor model text can inject context.
        for key in ("preferences", "personal_analysis", "conversation_summary"):
            if (state.get("personal_context") or {}).get(key):
                context[key] = state["personal_context"][key]
        features = state.get("features")
        if features is not None:
            # 已保存记录沿用当时分数与版本；临时问卷才重新预测，编码按规范翻译成中文。
            context["prediction"] = state.get(
                "saved_prediction"
            ) or await asyncio.to_thread(self.health.predictor.predict, features)
            context["questionnaire"] = describe_features(features)
        await publish(
            state.get("callback"),
            "progress",
            {"node": "prepare_context", "status": "completed"},
        )
        annotate(history_count=len(context["history"]))
        return {"context": context}

    @traced("qa.generate")
    async def generate(self, state):
        from diabetes_platform.domain.health.service import evidence_for

        sources = state["sources"]
        common = {"query": state["resolution"], "retrieval": state["retrieval"]}
        if self.health.mode == "demo":
            return {
                "result": {
                    **common,
                    "status": "demo_excerpt",
                    "answer": "离线检索原文，未调用大模型：\n"
                    + "\n".join(
                        item["title"] + "：" + item["text"] for item in sources
                    ),
                    "evidence": sources,
                }
            }
        await publish(
            state.get("callback"),
            "progress",
            {"node": "generate_answer", "status": "running"},
        )
        try:
            callback = state.get("callback")
            kwargs = (
                {"callback": callback}
                if callback
                and "callback"
                in inspect.signature(self.health.gateway.generate).parameters
                else {}
            )
            content = await self.health.gateway.generate(
                "answer",
                state["resolution"]["rewritten_question"],
                state["context"],
                sources,
                **kwargs,
            )
            if hasattr(self.health.knowledge, "current"):
                current = {
                    item["id"] for item in await self.health.knowledge.current(sources)
                }
                if not set(content["citations"]) <= current:
                    raise ModelUnavailable("引用资料在生成期间已停用，请重新检索")
            await publish(
                callback, "progress", {"node": "generate_answer", "status": "completed"}
            )
            return {
                "result": {
                    **common,
                    "status": "available",
                    "answer": content["answer"],
                    "evidence": evidence_for(content, sources),
                    "context_budget": content.get("_context_budget"),
                }
            }
        except (ModelUnavailable, AppError) as error:
            await publish(
                state.get("callback"),
                "reset",
                {"message": "回答未通过完整校验，已清除生成草稿"},
            )
            return {
                "result": {
                    **common,
                    "status": "unavailable",
                    "answer": str(error)
                    if isinstance(error, ModelOverloaded)
                    else "大模型暂时不可用，或回答的格式与引用未通过校验。",
                    "evidence": [],
                    **(
                        {"error_code": "model_overloaded", "retryable": True}
                        if isinstance(error, ModelOverloaded)
                        else {}
                    ),
                }
            }

    @traced("qa.answer")
    async def answer(
        self,
        question,
        features=None,
        history=None,
        saved_prediction=None,
        *,
        concept_id=None,
        use_web=False,
        callback=None,
        personal_context=None,
        allow_retrieval_retry=False,
    ):
        from diabetes_platform.domain.health.model_consent import require_operation

        require_operation(
            self.health.model_disclosure(),
            assessment=features is not None or saved_prediction is not None,
            history=bool(
                history or (personal_context or {}).get("conversation_summary")
            ),
            memory=bool((personal_context or {}).get("preferences")),
            analysis=bool((personal_context or {}).get("personal_analysis")),
        )
        state = await self.graph.ainvoke(
            {
                "question": question,
                "features": features,
                "history": history or [],
                "personal_context": personal_context or {},
                "allow_retrieval_retry": allow_retrieval_retry,
                "saved_prediction": saved_prediction,
                "concept_id": concept_id,
                "use_web": use_web,
                "callback": callback,
            }
        )
        return state["result"]
