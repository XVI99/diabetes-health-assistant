"""Personal DataAgent: local intent -> bounded owner read -> statistics -> report."""

import asyncio

from langgraph.graph import END, START, StateGraph

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.personal.analysis import build_analysis
from diabetes_platform.domain.personal.analysis_planning import (
    METRIC_LABELS,
    NUMERIC,
    plan_question,
    today_shanghai,
)
from diabetes_platform.schemas.personal_analytics import PersonalAnalysisPlan


class PersonalDataAgent:
    def __init__(self, repository, predictor):
        self.repository, self.predictor = repository, predictor
        graph = StateGraph(dict)
        graph.add_node("understand_personal_query", self.resolve)
        graph.add_node("owner_scoped_read", self.read)
        graph.add_node("statistics_and_comparison", self.analyze)
        graph.add_node("prediction_contributions", self.explain)
        graph.add_edge(START, "understand_personal_query")
        graph.add_conditional_edges(
            "understand_personal_query",
            lambda state: "result" in state,
            {True: END, False: "owner_scoped_read"},
        )
        graph.add_edge("owner_scoped_read", "statistics_and_comparison")
        graph.add_edge("statistics_and_comparison", "prediction_contributions")
        graph.add_edge("prediction_contributions", END)
        self.graph = graph.compile()

    def catalog(self):
        return {
            "metrics": [
                {
                    "name": name,
                    "label": label,
                    "kind": "count"
                    if name == "count"
                    else "numeric"
                    if name in NUMERIC
                    else "category",
                }
                for name, label in METRIC_LABELS.items()
            ],
            "group_by": ["day", "week", "month"],
            "max_days": 366,
            "max_records": 5000,
            "timezone": "Asia/Shanghai",
            "external_calls": False,
            "notice": "仅使用本人已保存测评；年龄和收入是分组编码，分类字段统计选项分布；不存在未记录的血糖等数据。",
        }

    async def resolve(self, state):
        request = state["request"]
        if request.plan is not None:
            plan = request.plan
        else:
            parsed = plan_question(request.question)
            if parsed["status"] != "planned":
                return {**state, "result": parsed}
            plan = PersonalAnalysisPlan.model_validate(parsed["plan"])
        if plan.end > today_shanghai():
            raise AppError("结束日期不能晚于上海时区今天", 422)
        return {**state, "plan": plan, "nodes": ["understand_personal_query"]}

    async def read(self, state):
        snapshot = await asyncio.to_thread(
            self.repository.load, state["user_id"], state["plan"]
        )
        return {
            **state,
            "snapshot": snapshot,
            "nodes": [*state["nodes"], "owner_scoped_read"],
        }

    async def analyze(self, state):
        result = await asyncio.to_thread(
            build_analysis, state["snapshot"], state["plan"]
        )
        result["plan"] = state["plan"].model_dump(mode="json")
        # The template has placeholders only; parameter values and owner IDs are never returned.
        result["query_policy"] = {
            "engine": "SQLAlchemy + SQLGlot",
            "owner_filter": "server_session",
            "read_only": True,
            "bounded": True,
            "sql_template": state["snapshot"]["sql_templates"],
        }
        result["nodes"] = [*state["nodes"], "statistics_and_comparison"]
        return {**state, "result": result}

    async def explain(self, state):
        result, plan = state["result"], state["plan"]
        if plan.explain:
            comparison = result.get("comparison") or {}
            if (
                comparison.get("kind") != "records"
                or comparison.get("status") != "compared"
            ):
                explanation = {
                    "status": "unavailable",
                    "message": "预测贡献分析需要两条有效记录，不对时间段均值给出个人因果归因。",
                }
            else:
                try:
                    explanation = await asyncio.to_thread(
                        self.predictor.explain_change,
                        comparison["before"],
                        comparison["after"],
                    )
                except AppError as error:
                    explanation = {"status": "unavailable", "message": str(error)}
            result["explanation"] = explanation
            if explanation["status"] == "available":
                result["summary"] += (
                    "\n已用当前同版本模型完成输入变化贡献分解，贡献之和与分数差对账；这不是医学病因解释。"
                )
            else:
                result["summary"] += "\n预测贡献未计算：" + explanation["message"]
            result["nodes"].append("prediction_contributions")
        return {**state, "result": result}

    async def run(self, user_id, request):
        try:
            async with asyncio.timeout(60):
                state = await self.graph.ainvoke(
                    {"user_id": user_id, "request": request}
                )
                return state["result"]
        except TimeoutError as error:
            raise AppError("个人分析超过60秒，请缩小范围后重试", 504) from error
