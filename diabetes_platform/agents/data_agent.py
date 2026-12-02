# 第7阶段实现；对应讲解见 doc/07 阶段教程。
"""A typed, streaming DataAgent with parallel recall and bounded SQL repair."""

import asyncio
import logging
import operator
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, TypedDict
from zoneinfo import ZoneInfo

import jieba.analyse
import pandas as pd
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from diabetes_platform.core.errors import AppError, ModelUnavailable
from diabetes_platform.domain.analytics.catalog import expected_sql, prune_schema
from diabetes_platform.domain.analytics.sql_policy import validate_sql
from diabetes_platform.infrastructure.analytics.warehouse import warehouse_sql
from diabetes_platform.schemas.analytics import KeywordExpansion, SchemaSelection

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgentContext:
    repository: object
    metadata: object
    gateway: object
    mode: str
    settings: object


class QueryState(TypedDict, total=False):
    trusted_template: bool
    query: object
    schema: dict
    source: dict
    sql: str
    parameters: dict
    result: dict
    catalog: dict
    query_catalog: dict
    alignment: dict
    keywords: dict
    retrieved_columns: list
    retrieved_metrics: list
    retrieved_values: list
    merged: dict
    selected: dict
    selected_metrics: list
    environment: dict
    attempts: int
    error: str | None
    explain: dict
    steps: Annotated[list, operator.add]


def workflow_node(name, function):
    async def invoke(state, runtime: Runtime[AgentContext]):
        started = time.perf_counter()
        runtime.stream_writer({"node": name, "state": "running"})
        logger.info("agent_node_started node=%s", name)
        try:
            value = await function(state, runtime)
        except BaseException:
            runtime.stream_writer({"node": name, "state": "failed"})
            logger.warning("agent_node_failed node=%s", name)
            raise
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        event = {"node": name, "state": "completed", "elapsed_ms": elapsed}
        runtime.stream_writer(event)
        logger.info("agent_node_completed node=%s duration_ms=%s", name, elapsed)
        return {**value, "steps": [event]}

    return invoke


class DataAgent:
    def __init__(self, repository, metadata_index, gateway, mode, settings=None):
        self.repository, self.metadata_index, self.gateway, self.mode = (
            repository,
            metadata_index,
            gateway,
            mode,
        )
        self.settings = settings or metadata_index.settings
        graph = StateGraph(QueryState, context_schema=AgentContext)
        nodes = {
            "load_context": self.load_context,
            "extract_keywords": self.extract_keywords,
            "recall_columns": self.recall_columns,
            "recall_metrics": self.recall_metrics,
            "recall_values": self.recall_values,
            "merge_retrieved_info": self.merge,
            "filter_table": self.filter_table,
            "filter_metric": self.filter_metric,
            "schema_pruning": self.schema,
            "generate_sql": self.generate,
            "validate_sql": self.validate,
            "correct_sql": self.correct,
            "readonly_execution": self.execute,
        }
        for name, function in nodes.items():
            graph.add_node(name, workflow_node(name, function))
        graph.add_edge(START, "load_context")
        graph.add_edge("load_context", "extract_keywords")
        for node in ("recall_columns", "recall_metrics", "recall_values"):
            graph.add_edge("extract_keywords", node)
        graph.add_edge(
            ["recall_columns", "recall_metrics", "recall_values"],
            "merge_retrieved_info",
        )
        for before, after in [
            ("merge_retrieved_info", "filter_table"),
            ("filter_table", "filter_metric"),
            ("filter_metric", "schema_pruning"),
            ("schema_pruning", "generate_sql"),
            ("generate_sql", "validate_sql"),
        ]:
            graph.add_edge(before, after)
        graph.add_conditional_edges(
            "validate_sql",
            lambda state: "correct_sql" if state.get("error") else "readonly_execution",
            {"correct_sql": "correct_sql", "readonly_execution": "readonly_execution"},
        )
        graph.add_edge("correct_sql", "validate_sql")
        graph.add_edge("readonly_execution", END)
        self.graph = graph.compile()

    def context(self):
        return AgentContext(
            self.repository, self.metadata_index, self.gateway, self.mode, self.settings
        )

    async def load_context(self, state, runtime):
        ctx = runtime.context
        query = state["query"]
        info, values, catalog, db = await asyncio.gather(
            ctx.repository.ainfo(),
            ctx.repository.avalues(),
            ctx.repository.acatalog(),
            ctx.repository.adb_info(),
        )
        if catalog["snapshot_sha"] != info["sha256"]:
            raise AppError("元数据与数据快照在查询期间发生变化，请重试", 409)
        for name in ("channel", "age_band"):
            if (
                getattr(query, name) is not None
                and getattr(query, name) not in values[name]
            ):
                raise AppError("筛选值不在已审核维度目录中", 422)
        if not state.get("trusted_template"):
            await ctx.metadata.ensure_current()
        alignment = {"selected": {}, "decisions": []}
        if not state.get("trusted_template") and query.align_dimensions:
            alignment = ctx.metadata.align(
                query.question, {"channel": query.channel, "age_band": query.age_band}
            )
            query = type(query).model_validate(
                {**query.model_dump(), **alignment["selected"]}
            )
        warehouse = (
            await ctx.repository.aquery_catalog() if query.layout == "warehouse" else {}
        )
        if warehouse and warehouse["snapshot_sha"] != info["sha256"]:
            raise AppError("多表元数据与业务快照不一致", 409)
        if (
            warehouse
            and ctx.metadata.query_catalog
            and warehouse["sha256"] != ctx.metadata.query_catalog["sha256"]
        ):
            await ctx.metadata.start()
        today = datetime.now(ZoneInfo("Asia/Shanghai"))
        return {
            "query": query,
            "source": info,
            "catalog": catalog,
            "query_catalog": warehouse,
            "alignment": alignment,
            "environment": {
                "date": today.date().isoformat(),
                "weekday": today.strftime("%A"),
                "quarter": f"Q{(today.month - 1) // 3 + 1}",
                "timezone": "Asia/Shanghai",
                **db,
            },
        }

    async def extract_keywords(self, state, runtime):
        ctx = runtime.context
        base = await asyncio.to_thread(
            jieba.analyse.extract_tags,
            state["query"].question,
            topK=ctx.settings.analytics_keyword_limit,
        )
        expanded = {"fields": [], "metrics": [], "values": []}
        if (
            ctx.mode == "live"
            and state["query"].enhance_retrieval
            and not state.get("trusted_template")
        ):

            async def expand(payload):
                return await ctx.gateway.generate(
                    "retrieval_expand",
                    payload["question"],
                    {"confirmed_query": state["query"].model_dump(mode="json")},
                    [],
                )

            # LCEL owns this small chain; LiteLLM and strict contracts stay at the
            # gateway boundary, so new nodes do not bypass provider policy.
            content = await (
                RunnableLambda(expand) | RunnableLambda(KeywordExpansion.model_validate)
            ).ainvoke({"question": state["query"].question})
            expanded = content.model_dump()
        return {
            "keywords": {
                key: list(
                    dict.fromkeys(
                        base
                        + [
                            word[:80]
                            for word in words
                            if isinstance(word, str) and word.strip()
                        ][: ctx.settings.analytics_expansion_limit]
                    )
                )
                for key, words in expanded.items()
            }
        }

    async def _recall(self, state, runtime, key, kind):
        if state.get("trusted_template"):
            return {key: []}
        question = state["query"].question
        keywords = state["keywords"][
            {"field": "fields", "metric": "metrics", "dimension_value": "values"}[kind]
        ]
        rows = await runtime.context.metadata.recall_kind(
            question,
            keywords,
            kind,
            state["query"].metadata_method,
            warehouse=state["query"].layout == "warehouse",
        )
        return {key: rows}

    async def recall_columns(self, state, runtime):
        return await self._recall(state, runtime, "retrieved_columns", "field")

    async def recall_metrics(self, state, runtime):
        return await self._recall(state, runtime, "retrieved_metrics", "metric")

    async def recall_values(self, state, runtime):
        return await self._recall(state, runtime, "retrieved_values", "dimension_value")

    async def merge(self, state, runtime):
        warehouse = state["query_catalog"]
        if not warehouse:
            return {
                "merged": {
                    "tables": ["health_daily"],
                    "metrics": [state["query"].metric],
                    "required_tables": ["health_daily"],
                }
            }
        _, _, required = warehouse_sql(state["query"])
        metric_ids = {
            state["query"].metric,
            *[item["metadata"]["name"] for item in state["retrieved_metrics"]],
        }
        columns = {item["metadata"]["id"] for item in state["retrieved_columns"]}
        for name in metric_ids:
            if name in warehouse["metrics"]:
                columns.update(warehouse["metrics"][name]["columns"])
        for item in state["retrieved_values"]:
            columns.add(item["metadata"]["column"])
        tables = set(required) | {
            warehouse["columns"][key]["table"]
            for key in columns
            if key in warehouse["columns"]
        }
        # Complete PKs/FKs for candidate tables. The policy compiler separately
        # fixes all three cohort join keys; a model may never omit them.
        for name in tables:
            columns.update(
                key
                for key, item in warehouse["columns"].items()
                if item["table"] == name and item["primary_key"]
            )
        for relation in warehouse["relations"]:
            if relation["table"] in tables:
                columns.update(
                    relation["table"] + "." + key for key in relation["columns"]
                )
        return {
            "merged": {
                "tables": sorted(tables),
                "metrics": sorted(metric_ids),
                "columns": sorted(columns),
                "required_tables": required,
            }
        }

    async def filter_table(self, state, runtime):
        selected = {
            "tables": state["merged"]["tables"],
            "metrics": state["merged"]["metrics"],
            "columns": [],
        }
        ctx = runtime.context
        if (
            ctx.mode == "live"
            and state["query"].enhance_retrieval
            and not state.get("trusted_template")
        ):

            async def select_schema(payload):
                return await ctx.gateway.generate(
                    "schema_filter", state["query"].question, payload, []
                )

            result = await (
                RunnableLambda(select_schema)
                | RunnableLambda(SchemaSelection.model_validate)
            ).ainvoke(
                {
                    "confirmed_query": state["query"].model_dump(mode="json"),
                    "candidates": state["merged"],
                }
            )
            if (
                not set(result.tables) <= set(selected["tables"])
                or not set(result.metrics) <= set(selected["metrics"])
                or not set(result.columns) <= set(state["merged"].get("columns", []))
            ):
                raise AppError("模型剪枝选择了候选外的表或指标", 422)
            selected = result.model_dump()
        selected["tables"] = sorted(
            set(selected["tables"]) | set(state["merged"]["required_tables"])
        )
        return {"selected": selected}

    async def filter_metric(self, state, runtime):
        return {
            "selected_metrics": sorted(
                set(state["selected"]["metrics"]) | {state["query"].metric}
            )
        }

    async def schema(self, state, runtime):
        recalled = (
            state["retrieved_columns"]
            + state["retrieved_metrics"]
            + state["retrieved_values"]
        )
        schema = prune_schema(state["query"], recalled, state["catalog"])
        if state["query_catalog"]:
            catalog = state["query_catalog"]
            required_columns = set()
            for metric in state["selected_metrics"]:
                if metric in catalog["metrics"]:
                    required_columns.update(catalog["metrics"][metric]["columns"])
            required_columns.update(
                key
                for key, item in catalog["columns"].items()
                if item["table"] in state["selected"]["tables"] and item["primary_key"]
            )
            # A model may remove irrelevant measures but cannot remove binding,
            # aggregation or join columns required by the confirmed plan.
            selected_columns = required_columns | set(
                state["selected"].get("columns", [])
            )
            schema = {
                "tables": {
                    name: {
                        **catalog["tables"][name],
                        "columns": {
                            key: value
                            for key, value in catalog["columns"].items()
                            if value["table"] == name and key in selected_columns
                        },
                    }
                    for name in state["selected"]["tables"]
                },
                "metric": catalog["metrics"][state["query"].metric],
                "metrics": {
                    name: catalog["metrics"][name]
                    for name in state["selected_metrics"]
                    if name in catalog["metrics"]
                },
                "relations": [
                    row
                    for row in catalog["relations"]
                    if row["table"] in state["selected"]["tables"]
                ],
                "matched_metadata": schema["matched_metadata"],
                "catalog_sha": catalog["sha256"],
            }
        return {"schema": schema}

    def _expected(self, state):
        if state["query"].layout == "warehouse":
            sql, parameters, _ = warehouse_sql(state["query"])
            return sql, parameters
        return expected_sql(state["query"], state["catalog"])

    async def _generate(self, state, runtime, correction=""):
        expected, parameters = self._expected(state)
        candidate = expected
        live = runtime.context.mode == "live" and not state.get("trusted_template")
        if live:
            content = await runtime.context.gateway.generate(
                "sql_correct" if correction else "sql",
                state["query"].question,
                {
                    "confirmed_query": state["query"].model_dump(mode="json"),
                    "pruned_schema": state["schema"],
                    "required_sql_shape": expected,
                    "correction": correction,
                    "environment": state["environment"],
                },
                [],
            )
            candidate = content["sql"]
        return {
            "sql": candidate,
            "parameters": parameters,
            "attempts": state.get("attempts", 0) + (1 if live else 0),
        }

    async def generate(self, state, runtime):
        return await self._generate(state, runtime)

    async def validate(self, state, runtime):
        expected, _ = self._expected(state)
        try:
            canonical = validate_sql(state["sql"], expected)
            plan = await runtime.context.repository.aexplain(
                canonical, state["parameters"]
            )
            return {"sql": canonical, "explain": plan, "error": None}
        except AppError as error:
            if (
                error.status != 422
                or state.get("attempts", 0) >= 2
                or runtime.context.mode != "live"
                or state.get("trusted_template")
            ):
                raise
            return {"error": str(error)}

    async def correct(self, state, runtime):
        return await self._generate(state, runtime, state["error"])

    async def execute(self, state, runtime):
        repo = runtime.context.repository
        if await repo.ainfo() != state["source"]:
            raise AppError("业务快照在查询期间已更新，请重新核对后查询", 409)
        rows = await repo.aexecute(state["sql"], state["parameters"])
        if await repo.ainfo() != state["source"]:
            raise AppError("业务快照在查询期间已更新，请重新核对后查询", 409)
        current = await repo.acatalog()
        if current["sha256"] != state["catalog"]["sha256"]:
            raise AppError("元数据目录在查询期间已更新，请重新确认后查询", 409)
        if (
            state["query_catalog"]
            and (await repo.aquery_catalog())["sha256"]
            != state["query_catalog"]["sha256"]
        ):
            raise AppError("多表元数据发布记录已更新，请重试", 409)
        frame = pd.DataFrame(rows)
        for index, row in frame.iterrows():
            rows[index]["value"] = (
                None
                if pd.isna(row["value"])
                else int(row["value"])
                if state["catalog"]["metrics"][state["query"].metric]["unit"] == "人次"
                else float(row["value"])
            )
        live = runtime.context.mode == "live" and not state.get("trusted_template")
        trace = [
            {
                "node": "schema_pruning",
                "columns": list(state["schema"].get("fields", {})),
                "metadata_hits": sum(
                    len(state[key])
                    for key in (
                        "retrieved_columns",
                        "retrieved_metrics",
                        "retrieved_values",
                    )
                ),
                "metadata_method": state["query"].metadata_method,
                "dimension_alignment": state["alignment"],
            },
            {
                "node": "nl2sql_and_validation",
                "mode": "live_constrained_generation"
                if live
                else "confirmed_internal_template"
                if state.get("trusted_template")
                else "deterministic_template_not_llm",
                "attempts": state["attempts"],
            },
            {"node": "readonly_execution", "rows": len(rows)},
        ]
        return {
            "result": {
                "status": "no_data"
                if not rows or all(row["value"] is None for row in rows)
                else "completed",
                "rows": rows,
                "sql": state["sql"],
                "parameters": state["parameters"],
                "schema": state["schema"],
                "source": state["source"],
                "metric": state["catalog"]["metrics"][state["query"].metric],
                "dimension_alignment": state["alignment"],
                "query": state["query"].model_dump(mode="json"),
                "trace": trace,
                "workflow": state.get("steps", []),
                "explain": state["explain"],
                "environment": state["environment"],
                "keywords": state["keywords"],
                "notice": "汇总统计不是临床诊断；比例按总分子/总分母计算，随访按筛查队列截至统一截止日记录。",
            }
        }

    async def run(self, query, trusted_template=False):
        try:
            result = await asyncio.wait_for(
                self.graph.ainvoke(
                    {"query": query, "trusted_template": trusted_template},
                    context=self.context(),
                ),
                timeout=self.settings.analytics_timeout,
            )
            result["result"]["workflow"] = result["steps"]
            return result["result"]
        except TimeoutError:
            raise AppError("问数超过本次等待预算，未自动重试模型", 504) from None
        except ModelUnavailable:
            raise AppError("问数模型暂时不可用", 503) from None

    async def compare(self, request):
        baseline, report = await asyncio.gather(
            self.run(request.baseline), self.run(request.report)
        )
        if baseline["source"] != report["source"]:
            raise AppError("两期使用的数据快照不同，请重新查询", 409)

        def keyed(result):
            return {
                str(row.get("label", "全部")): row["value"]
                for row in result["rows"]
                if row["value"] is not None
            }

        before, after = keyed(baseline), keyed(report)
        differences = [
            {
                "label": label,
                "baseline": before.get(label),
                "report": after.get(label),
                "delta": after[label] - before[label]
                if label in before and label in after
                else None,
            }
            for label in sorted(set(before) | set(after))
        ]
        return {
            "baseline": baseline,
            "report": report,
            "differences": differences,
            "notice": "缺失分组不自动填0；不同队列随访观察时长可能不同，期间差异不是治疗效果或医学因果。",
        }

    async def run_confirmed(self, query):
        # Internal component plans still pass the same schema, SQL and read-only checks.
        # This flag is never exposed as an HTTP input field.
        return await self.run(query, trusted_template=True)

    async def run_tracked(self, query, on_event):
        result, steps = None, []
        async with asyncio.timeout(self.settings.analytics_timeout):
            async for mode, chunk in self.graph.astream(
                {"query": query, "trusted_template": False},
                context=self.context(),
                stream_mode=["custom", "updates"],
            ):
                if mode == "custom":
                    await on_event(chunk)
                    if chunk.get("state") == "completed":
                        steps.append(chunk)
                else:
                    for value in chunk.values():
                        if isinstance(value, dict) and "result" in value:
                            result = value["result"]
        if result is None:
            raise AppError("工作流未产生完整结果", 503)
        result["workflow"] = steps
        return result
