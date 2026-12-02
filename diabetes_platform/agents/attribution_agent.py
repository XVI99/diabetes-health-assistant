# 第7阶段实现；对应讲解见 doc/07 阶段教程。
"""Independent AttributionAgent cooperates with DataAgent using confirmed component queries."""

import asyncio
from fractions import Fraction
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.analytics.decompositions import additive, finalized, followup_product, kitagawa


class AttributionState(TypedDict, total=False):
    request: object
    method: str
    components: list
    data: dict
    source: dict
    result: dict


class AttributionAgent:
    def __init__(self, data_agent):
        self.data_agent = data_agent
        graph = StateGraph(AttributionState)
        for name, function in [
            ("strategy_selection", self.choose),
            ("data_agent_components", self.collect),
            ("decomposition_and_reconciliation", self.calculate),
        ]:
            graph.add_node(name, function)
        graph.add_edge(START, "strategy_selection")
        graph.add_edge("strategy_selection", "data_agent_components")
        graph.add_edge("data_agent_components", "decomposition_and_reconciliation")
        graph.add_edge("decomposition_and_reconciliation", END)
        self.graph = graph.compile()

    async def choose(self, state):
        request = state["request"]
        metric = request.baseline.metric
        method = request.strategy
        if method == "auto":
            method = "ratio" if metric.endswith("_rate") else "product" if metric == "followups" else "additive"
        if method == "product":
            if metric != "followups":
                raise AppError("乘积分解在本章只支持同队列随访人次", 422)
            metrics = ["screenings", "marked", "followups"]
            group = "none"
        elif method == "ratio":
            if metric not in {"mark_rate", "followup_rate"}:
                raise AppError("比率分解需要已定义的比例指标", 422)
            metrics = ["marked", "screenings"] if metric == "mark_rate" else ["followups", "marked"]
            group = request.dimension
        else:
            if metric not in {"screenings", "marked", "followups"}:
                raise AppError("分组差额只用于可加总人次指标", 422)
            metrics = [metric]
            group = request.dimension
        jobs = []
        for period in ("baseline", "report"):
            for name in metrics:
                query = getattr(request, period).model_copy(
                    update={
                        "metric": name,
                        "group_by": group,
                        "order": "label",
                        "question": "读取已确认归因的同口径组件",
                    }
                )
                jobs.append((period, name, query))
        return {"method": method, "components": jobs}

    async def collect(self, state):
        jobs = state["components"]
        results = await asyncio.gather(*(self.data_agent.run_confirmed(query) for _, _, query in jobs))
        source = results[0]["source"]
        if any(result["source"] != source for result in results):
            raise AppError("归因组件来自不同数据快照，请重新查询", 409)
        data = {"baseline": {}, "report": {}}
        for (period, name, _), result in zip(jobs, results):
            data[period][name] = {
                str(row.get("label", "全部")): Fraction(row["value"])
                for row in result["rows"]
                if row["value"] is not None
            }
        return {"source": source, "data": data}

    async def calculate(self, state):
        a, b = state["data"]["baseline"], state["data"]["report"]
        metric = state["request"].baseline.metric
        try:
            if state["method"] == "product":
                if any("全部" not in values for values in [*a.values(), *b.values()]):
                    raise AppError("期间没有完整的队列汇总", 422)
                values = followup_product(
                    {name: values["全部"] for name, values in a.items()},
                    {name: values["全部"] for name, values in b.items()},
                )
            elif state["method"] == "ratio":
                numerator, denominator = ("marked", "screenings") if metric == "mark_rate" else ("followups", "marked")
                values = kitagawa(a[numerator], a[denominator], b[numerator], b[denominator])
            else:
                values = additive(a[metric], b[metric])
            before, after, rows, details = values
            result = {"status": "completed", **finalized(before, after, rows, details, state["request"].top_k)}
        except AppError as error:
            result = {"status": "not_applicable", "reason": str(error)}
        return {
            "result": {
                **result,
                "method": state["method"],
                "source": state["source"],
                "scope": state["request"].model_dump(mode="json"),
                "trace": [
                    {
                        "agent": "DataAgent",
                        "component_queries": len(state["components"]),
                        "origin": "confirmed_programmatic_no_extra_llm",
                    },
                    {"agent": "AttributionAgent", "method": state["method"]},
                ],
                "notice": "这是同一快照中的统计贡献分配，不是个人患病原因、医学因果或干预疗效；原始记录缺失与队列观察时长仍须核对。",
            }
        }

    async def run(self, request):
        try:
            return (await asyncio.wait_for(self.graph.ainvoke({"request": request}), timeout=100))["result"]
        except TimeoutError as error:
            raise AppError("归因超过等待预算", 504) from error

    async def run_tracked(self, request, on_event):
        result = None
        async with asyncio.timeout(100):
            async for update in self.graph.astream({"request": request}, stream_mode="updates"):
                for node, value in update.items():
                    await on_event({"node": node, "state": "completed"})
                    if isinstance(value, dict) and "result" in value:
                        result = value["result"]
        if result is None:
            raise AppError("工作流未产生完整结果", 503)
        return result
