"""Verify real async MySQL, typed hybrid recall and Qwen with the existing snapshot."""

import asyncio
import json
import time

from sqlalchemy import text

from diabetes_platform.agents.data_agent import DataAgent
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.domain.analytics.planning import draft_query
from diabetes_platform.infrastructure.analytics.metadata import MetadataIndex
from diabetes_platform.infrastructure.analytics.store import AnalyticsRepository
from diabetes_platform.infrastructure.llm.gateway import LLMGateway
from diabetes_platform.infrastructure.retrieval.bge_m3 import BgeM3Embedder
from diabetes_platform.infrastructure.retrieval.managed import (
    EmbeddingClient,
    VectorIndex,
)
from diabetes_platform.schemas.analytics import AnalyticsQuery, NaturalQuery


async def verify(output):
    settings = Settings()
    repository = AnalyticsRepository(settings.analytics_read_url)
    embedder = (
        BgeM3Embedder(settings)
        if settings.embedding_backend == "bge_m3"
        else EmbeddingClient(settings)
    )
    vectors = VectorIndex(settings, embedder)
    index = MetadataIndex(settings, vectors, repository)
    gateway = LLMGateway(settings)
    agent = DataAgent(repository, index, gateway, settings.mode, settings)
    report = {
        "status": "running",
        "scope": "existing_authorized_aggregate_snapshot; no_patient_records; no_business_data_replacement",
    }
    started = time.perf_counter()
    try:
        report["stage"] = "native_mysql"
        before = await repository.ainfo()
        if repository.engine.dialect.name != "mysql":
            raise AssertionError("real_mysql_required")
        catalog = await repository.aquery_catalog()
        async with repository._sessions()() as session:
            grants = " ".join(
                str(row[0]).upper()
                for row in (
                    await session.execute(text("SHOW GRANTS FOR CURRENT_USER"))
                ).all()
            )
            readonly = "SELECT" in grants and not any(
                word in grants
                for word in (
                    "ALL PRIVILEGES",
                    "INSERT",
                    "UPDATE",
                    "DELETE",
                    "CREATE",
                    "DROP",
                )
            )
            if not readonly:
                raise AssertionError("select_only_account_required")
        report["database"] = {
            "driver": repository.async_engine.dialect.driver,
            "readonly_grants": readonly,
            "tables": len(catalog["tables"]),
            "columns": len(catalog["columns"]),
            "metrics": len(catalog["metrics"]),
            "relations": len(catalog["relations"]),
            "source": before["source"],
            "rows": before["rows"],
        }
        print("native MySQL and metadata verified", flush=True)
        report["stage"] = "index_metadata"
        await index.start()
        report["retrieval_methods"] = index.methods
        report["indexed_warehouse_metadata"] = len(index.workflow_chunks)
        print("real model metadata indexes ready", flush=True)
        report["stage"] = "reconcile_warehouse"
        coverage = await repository.acoverage()
        matches = []
        for metric in (
            "screenings",
            "marked",
            "followups",
            "mark_rate",
            "followup_rate",
        ):
            for group in ("none", "day", "channel", "age_band"):
                query = AnalyticsQuery(
                    question="已确认内部口径对照",
                    start=coverage["start"],
                    end=coverage["end"],
                    metric=metric,
                    group_by=group,
                )
                legacy = await agent.run_confirmed(query)
                warehouse = await agent.run_confirmed(
                    query.model_copy(update={"layout": "warehouse"})
                )
                if legacy["rows"] != warehouse["rows"]:
                    raise AssertionError("warehouse_grain_or_rate_mismatch")
                matches.append(
                    {"metric": metric, "group_by": group, "status": "passed"}
                )
        report["aggregate_vs_warehouse"] = matches
        print("20 metric/group comparisons passed", flush=True)
        report["stage"] = "typed_retrieval_methods"
        methods = []
        for method in index.methods:
            hits = await index.recall_kind(
                "社区随访记录比例", ["随访记录比例"], "metric", method, warehouse=True
            )
            if method != "sql_exact" and not hits:
                raise AssertionError("typed_retrieval_empty")
            if any(item["metadata"]["kind"] != "metric" for item in hits):
                raise AssertionError("mixed_recall_kind")
            methods.append(
                {
                    "method": method,
                    "hits": len(hits),
                    "status": "passed",
                    "note": "exact_value_route_has_no_metric_hits"
                    if method == "sql_exact"
                    else "real_method_executed",
                }
            )
        report["typed_retrieval"] = methods
        report["stage"] = "qwen_full_workflow"
        question = "2026年10月1日至7日社区的随访比例，按年龄组统计"
        planned = await draft_query(
            NaturalQuery(question=question), repository, index, gateway, "live"
        )
        if planned["status"] != "ready_for_confirmation":
            report["planning_questions"] = planned["questions"]
            raise AssertionError("live_query_plan_not_ready")
        events = []

        async def progress(event):
            events.append(event)

        result = await agent.run_tracked(
            AnalyticsQuery.model_validate(planned["plan"]), progress
        )
        control = await agent.run_confirmed(
            AnalyticsQuery.model_validate({**planned["plan"], "layout": "aggregate"})
        )
        if result["rows"] != control["rows"] or not result["explain"]["checked"]:
            raise AssertionError("live_result_mismatch")
        report["live_model"] = {
            "model": settings.model,
            "planning_origin": planned["origin"],
            "plan": planned["plan"],
            "rows": result["rows"],
            "sql": result["sql"],
            "trace": result["trace"],
            "events": events,
            "explain": result["explain"],
        }
        if await repository.ainfo() != before:
            raise AssertionError("business_snapshot_changed")
        report.update(
            status="passed", stage="complete", business_snapshot_preserved=True
        )
    except Exception as error:
        report.update(status="failed", failure=type(error).__name__)
        print(
            "verification failed at " + report["stage"] + ": " + type(error).__name__,
            flush=True,
        )
    finally:
        await index.close()
        await vectors.close()
        await repository.aclose()
        report["seconds"] = round(time.perf_counter() - started, 2)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        json.dumps({key: report[key] for key in ("status", "stage", "seconds")}),
        flush=True,
    )
    return report["status"] == "passed"


if __name__ == "__main__":
    raise SystemExit(
        0
        if asyncio.run(
            verify(ROOT / "artifacts/query-workflow-upgrade/live-validation.json")
        )
        else 1
    )
