"""Bounded planner/tool coordinator. All reads are owner-scoped by server identity."""

import asyncio
import re
from contextlib import suppress

from pydantic import ValidationError

from diabetes_platform.agents.tool_runtime import (
    AnalysisArguments,
    AnalysisOutput,
    AnswerOutput,
    MemoryOutput,
    QuestionArguments,
    ToolRegistry,
    ToolRuntime,
    ToolSpec,
)
from diabetes_platform.core.errors import AppError, ModelUnavailable
from diabetes_platform.domain.health.events import publish
from diabetes_platform.domain.health.features import SCHEMA_VERSION
from diabetes_platform.domain.health.model_consent import permitted
from diabetes_platform.domain.health.routing import route_question
from diabetes_platform.domain.personal.analysis_planning import plan_question
from diabetes_platform.infrastructure.observability import traced
from diabetes_platform.schemas.assistant import AssistantIntent
from diabetes_platform.schemas.personal_analytics import PersonalAnalysisRequest

TOOL_LIMIT = 6
TOTAL_SECONDS = 100


def compile_plan(request, *, intent=None):
    question = request.question
    if re.search(
        r"其他用户|所有用户|他人|别人|user_id|\b(?:select|delete|drop|insert|update|union)\b",
        question,
        re.IGNORECASE,
    ):
        return {
            "status": "needs_clarification",
            "message": "这里只能查询本人记录，不接受SQL或其他用户标识。",
        }
    if re.search(
        r"删除|修改记录|更新记录|清空|开药|处方|药物剂量|记住|记一下", question
    ):
        return {
            "status": "needs_clarification",
            "message": "记录写操作和医疗处方不在助手工具范围内；记忆请到“我的记忆”核对后保存。",
        }
    routing = route_question(
        question, explicit_analysis=request.analysis_plan is not None, intent=intent,
    )
    if routing["route"] == "clarify":
        return {
            "status": "needs_clarification", "route": "clarify",
            "message": "请说明要查询的本人记录或健康知识，不能推断未提供的信息。",
        }
    analysis, knowledge = routing["analysis"], routing["knowledge"]
    parsed = None
    if analysis:
        if request.analysis_plan is not None:
            parsed = request.analysis_plan.model_dump(mode="json")
        else:
            clauses = re.split(r"[，。；;]|然后|并且|同时|再结合|结合", question)
            candidate = next(
                (
                    part
                    for part in clauses
                    if re.search(r"测评|记录|趋势|BMI|bmi|分数", part)
                ),
                question,
            )
            if re.search(r"最近两次|最近2次", candidate) and not re.search(
                r"比较|对比|为什么|为何", candidate
            ):
                candidate = "对比" + candidate
            value = plan_question(candidate)
            if value["status"] != "planned":
                return value
            parsed = value["plan"]
    tools = []
    if analysis:
        tools.append("analyze_my_records")
    if request.use_preferences:
        tools.append("recall_my_preferences")
    if knowledge:
        tools.append("answer_with_evidence")
    return {
        "status": "planned",
        "route": routing["route"],
        "routing": routing,
        "analysis_plan": parsed,
        "use_preferences": request.use_preferences,
        "knowledge": knowledge,
        "tools": tools,
        "tool_limit": TOOL_LIMIT,
        "total_timeout_seconds": TOTAL_SECONDS,
        "message": "请核对范围和步骤再执行；个人统计在本地完成，云端综合回答需另行授权。",
    }


def analysis_context(result):
    """Send computed facts and record references, never SQL or full questionnaire rows."""
    comparison = result.get("comparison")
    if comparison:
        comparison = {
            key: comparison[key]
            for key in (
                "kind",
                "status",
                "comparable",
                "score_delta",
                "changes",
                "items",
                "message",
            )
            if key in comparison
        }
    return {
        "summary": result.get("summary", "")[:5000],
        "record_count": result.get("record_count", 0),
        "metric": result.get("metric"),
        "plan": result.get("plan"),
        "groups": result.get("groups", [])[:12],
        "comparison": comparison,
        "basis": "validated_personal_records_not_medical_causality",
    }


class HealthAssistant:
    def __init__(self, repository, memory, personal_data_agent, health, observer):
        self.repository, self.memory = repository, memory
        self.data_agent, self.health, self.observer = (
            personal_data_agent,
            health,
            observer,
        )
        self._draining = set()

    @traced("qa.assistant_plan")
    async def plan(self, user_id, request):
        await asyncio.to_thread(
            self.repository.store.conversation, user_id, str(request.conversation_id)
        )
        # First apply deterministic policy before any model request.
        plan = compile_plan(request)
        if plan["status"] != "planned":
            return plan
        planner = "local"
        if request.planner == "model":
            if self.health.mode != "live":
                plan["planner_warning"] = "当前为离线模式，使用本地受限规划。"
            else:
                with permitted(self.health.model_disclosure(), request.model_consent):
                    try:
                        value = await self.health.gateway.generate(
                            "assistant_plan", request.question, {}, []
                        )
                        intent = AssistantIntent.model_validate(value)
                        plan = compile_plan(request, intent=intent)
                        planner = "model_intent_with_local_validation"
                    except (ModelUnavailable, ValidationError):
                        plan["planner_warning"] = (
                            "模型意图规划失败，已使用本地受限规划。"
                        )
        if plan["status"] != "planned":
            return plan
        plan["planner"] = planner
        row = await asyncio.to_thread(
            self.repository.create_task,
            user_id,
            str(request.conversation_id),
            request.question,
            plan,
        )
        return self.repository.public(row)

    async def _current(self, user_id, task_id, token):
        row = await asyncio.to_thread(self.repository.task, user_id, task_id)
        if row["status"] != "running" or row["token"] != token:
            raise AppError("任务已取消或失效", 409)
        await asyncio.to_thread(self.repository.check_current, row)
        return row

    async def _watch(self, user_id, task_id, token, operation):
        while not operation.done():
            await asyncio.sleep(0.25)
            try:
                await self._current(user_id, task_id, token)
            except AppError:
                operation.cancel()
                raise

    async def _release_late_claim(self, user_id, task_id, claim):
        """A database thread may commit after its HTTP await was canceled."""
        token = await claim
        if token is not None:
            await asyncio.to_thread(
                self.repository.end_execution,
                user_id,
                task_id,
                token,
                status="interrupted",
            )

    @traced("qa.assistant_execute")
    async def execute(self, user_id, task_id, body, *, callback=None):
        claim = asyncio.create_task(
            asyncio.to_thread(
                self.repository.claim, user_id, task_id, body.expected_revision
            )
        )
        try:
            token = await asyncio.shield(claim)
        except asyncio.CancelledError:
            cleanup = asyncio.create_task(
                self._release_late_claim(user_id, task_id, claim)
            )
            self._draining.add(cleanup)
            cleanup.add_done_callback(self._consume_operation)
            raise
        if token is None:
            return self.repository.public(
                await asyncio.to_thread(self.repository.task, user_id, task_id)
            )
        operation = asyncio.create_task(
            self._execute(user_id, task_id, token, body.model_consent, callback)
        )
        watcher = asyncio.create_task(self._watch(user_id, task_id, token, operation))
        try:
            async with asyncio.timeout(TOTAL_SECONDS):
                # Do not let a provider swallow the caller's cancellation or
                # the total deadline. Invalidate the execution before draining
                # the canceled child; late responses cannot commit.
                done, _ = await asyncio.wait(
                    {operation, watcher}, return_when=asyncio.FIRST_COMPLETED
                )
                if watcher in done:
                    await watcher
                return await asyncio.shield(operation)
        except asyncio.CancelledError:
            with suppress(AppError):
                await asyncio.to_thread(
                    self.repository.end_execution,
                    user_id,
                    task_id,
                    token,
                    status="interrupted",
                )
            if not asyncio.current_task().cancelling():
                raise AppError("任务已取消或失效，请刷新查看状态", 409) from None
            raise
        except TimeoutError:
            with suppress(AppError):
                await asyncio.to_thread(
                    self.repository.end_execution,
                    user_id,
                    task_id,
                    token,
                    status="interrupted",
                )
            raise AppError(
                "助手任务超时，已完成步骤保留；刷新后可显式继续", 504
            ) from None
        except Exception:
            with suppress(AppError):
                await asyncio.to_thread(
                    self.repository.end_execution,
                    user_id,
                    task_id,
                    token,
                    status="failed",
                )
            raise
        finally:
            watcher.cancel()
            operation.cancel()
            with suppress(asyncio.CancelledError, AppError):
                await watcher
            # asyncio.wait has a real bounded wait even if a third-party
            # coroutine suppresses CancelledError. Keep and consume late tasks;
            # their database token has already been revoked above.
            await asyncio.wait({operation}, timeout=0.5)
            self._draining.add(operation)
            operation.add_done_callback(self._consume_operation)

    def _consume_operation(self, operation):
        self._draining.discard(operation)
        with suppress(asyncio.CancelledError, Exception):
            operation.result()

    def _tools(self, user_id, row, token, callback, generation):
        """Every handler closes over server identity, never accepts an owner argument."""
        async def current():
            await self._current(user_id, row["id"], token)

        async def analyze(arguments):
            request = PersonalAnalysisRequest(plan=arguments.plan)
            return analysis_context(await self.data_agent.run(user_id, request))

        async def recall(arguments):
            profile = await asyncio.to_thread(
                self.memory.recall, user_id, arguments.question, include_all=False
            )
            return {
                "revision": profile["revision"],
                "selection": profile["selection"],
                "items": [
                    {key: item[key] for key in ("id", "kind", "content", "version")}
                    for item in profile["items"]
                ],
            }

        async def guarded_callback(event, data):
            await current()
            await publish(callback, event, data)

        async def answer(arguments):
            return await self.health.answer(
                arguments.question,
                generation["features"],
                generation["history"],
                generation["saved"],
                model_consent=generation["consent"],
                personal_context=generation["personal_context"],
                allow_retrieval_retry=True,
                callback=guarded_callback if callback else None,
            )

        registry = ToolRegistry()
        registry.register(ToolSpec(
            "analyze_my_records", AnalysisArguments, AnalysisOutput, analyze,
            timeout_seconds=40, max_attempts=2, retry_safe=True,
        ))
        registry.register(ToolSpec(
            "recall_my_preferences", QuestionArguments, MemoryOutput, recall,
            timeout_seconds=10, max_attempts=2, retry_safe=True,
        ))
        # Generation may cost money or have an unknown remote result. Never
        # automatically replay it even though it does not write a business table.
        registry.register(ToolSpec(
            "answer_with_evidence", QuestionArguments, AnswerOutput, answer,
            timeout_seconds=90, max_attempts=1,
        ))
        return ToolRuntime(
            registry, max_calls=TOOL_LIMIT, total_seconds=TOTAL_SECONDS,
            gate=current, observer=self.observer,
        )

    async def _invoke_tool(self, runtime, name, parameters, user_id, task_id, token, checkpoints):
        outcome = await runtime.invoke(name, parameters)
        checkpoints["_tool_runs"] = runtime.journal[-32:]
        await asyncio.to_thread(
            self.repository.checkpoint, user_id, task_id, token,
            checkpoints=checkpoints,
        )
        if not outcome.ok:
            statuses = {"permission_denied": 403, "not_found": 404, "stale_state": 409,
                        "invalid_arguments": 422, "unknown_tool": 422, "overloaded": 429,
                        "timeout": 504, "budget_exhausted": 429}
            raise AppError("工具执行未完成："+outcome.code, statuses.get(outcome.code, 503))
        return outcome.data

    async def _execute(self, user_id, task_id, token, consent, callback):
        row = await self._current(user_id, task_id, token)
        plan, checkpoints = row["plan"], dict(row["checkpoints"])
        generation = {}
        runtime = self._tools(user_id, row, token, callback, generation)
        if (
            not set(plan["tools"])
            <= {"analyze_my_records", "recall_my_preferences", "answer_with_evidence"}
            or len(plan["tools"]) > TOOL_LIMIT
        ):
            raise AppError("任务计划包含不支持的步骤，请重新规划", 409)
        for tool in plan["tools"]:
            if tool == "answer_with_evidence":
                continue
            await self._current(user_id, task_id, token)
            if tool in checkpoints:
                await publish(callback, "progress", {"node": tool, "status": "reused"})
                continue
            await publish(callback, "progress", {"node": tool, "status": "running"})
            if tool == "analyze_my_records":
                checkpoints[tool] = await self._invoke_tool(
                    runtime, tool, {"plan": plan["analysis_plan"]},
                    user_id, task_id, token, checkpoints,
                )
            else:
                profile = await self._invoke_tool(
                    runtime, tool, {"question": row["question"]},
                    user_id, task_id, token, checkpoints,
                )
                checkpoints["memory_ids"] = [item["id"] for item in profile["items"]]
                checkpoints[tool] = [
                    {
                        "id": item["id"],
                        "kind": item["kind"],
                        "content": item["content"],
                        "version": item["version"],
                    }
                    for item in profile["items"]
                ]
            await asyncio.to_thread(
                self.repository.checkpoint,
                user_id,
                task_id,
                token,
                checkpoints=checkpoints,
            )
            await publish(callback, "progress", {"node": tool, "status": "completed"})

        personal_context = {}
        if checkpoints.get("analyze_my_records"):
            personal_context["personal_analysis"] = checkpoints["analyze_my_records"]
        if checkpoints.get("recall_my_preferences"):
            personal_context["preferences"] = checkpoints["recall_my_preferences"]
        facts = checkpoints.get("analyze_my_records")
        if facts is not None and not facts["record_count"]:
            answer = {
                "status": "insufficient_records",
                "answer": facts["summary"] + "\n没有可用记录，未请求个性化模型建议。",
                "evidence": [],
                "personal_analysis": facts,
                "mode": "local_statistics",
            }
        elif not plan["knowledge"]:
            facts = checkpoints.get("analyze_my_records")
            answer = {
                "status": "available",
                "answer": facts["summary"] if facts else "已读取本次确认的偏好。",
                "evidence": [],
                "personal_analysis": facts,
                "mode": "local_statistics",
            }
        else:
            history = await asyncio.to_thread(
                self.memory.history, user_id, row["conversation_id"]
            )
            if history["conversation_summary"]:
                personal_context["conversation_summary"] = history[
                    "conversation_summary"
                ]
            conversation = await asyncio.to_thread(
                self.repository.store.conversation, user_id, row["conversation_id"]
            )
            features = saved = None
            if conversation["assessment_id"]:
                record = await asyncio.to_thread(
                    self.repository.store.assessment,
                    user_id,
                    conversation["assessment_id"],
                )
                saved = record["result"]["prediction"]
                if saved["schema_version"] != SCHEMA_VERSION:
                    raise AppError("关联问卷版本不受支持，请重新选择记录", 409)
                features = saved["features"]
            try:
                self.health.check_consent(
                    consent,
                    assessment=saved is not None,
                    history=bool(history["history"] or history["conversation_summary"]),
                    memory=bool(personal_context.get("preferences")),
                    analysis=bool(personal_context.get("personal_analysis")),
                )
            except AppError as error:
                if error.status not in {403, 409}:
                    raise
                return self.repository.public(
                    await asyncio.to_thread(
                        self.repository.checkpoint,
                        user_id,
                        task_id,
                        token,
                        status="waiting_consent",
                        result={
                            "status": "waiting_consent",
                            "message": str(error),
                            "required_scopes": ["question"]
                            + (["assessment"] if saved else [])
                            + (
                                ["history"]
                                if history["history"] or history["conversation_summary"]
                                else []
                            )
                            + (
                                ["memory"]
                                if personal_context.get("preferences")
                                else []
                            )
                            + (
                                ["analysis"]
                                if personal_context.get("personal_analysis")
                                else []
                            ),
                            "disclosure": self.health.model_disclosure(),
                        },
                    )
                )
            await self._current(user_id, task_id, token)
            await publish(
                callback,
                "progress",
                {"node": "answer_with_evidence", "status": "running"},
            )
            generation.update(
                features=features, history=history["history"], saved=saved,
                consent=consent, personal_context=personal_context,
            )
            answer = await self._invoke_tool(
                runtime, "answer_with_evidence", {"question": row["question"]},
                user_id, task_id, token, checkpoints,
            )
            # A failed generation is resumable, never saved as a successful task.
            if answer["status"] == "unavailable":
                return self.repository.public(
                    await asyncio.to_thread(
                        self.repository.checkpoint,
                        user_id,
                        task_id,
                        token,
                        status="failed",
                        result=answer,
                    )
                )
            answer["personal_analysis"] = personal_context.get("personal_analysis")
            await publish(
                callback,
                "progress",
                {"node": "answer_with_evidence", "status": "completed"},
            )
        await self._current(user_id, task_id, token)
        return await asyncio.to_thread(
            self.repository.complete, user_id, task_id, token, answer
        )
