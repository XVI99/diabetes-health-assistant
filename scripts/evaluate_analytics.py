"""Reproducible question planning, typed recall and JOIN execution evaluation.

No cloud call unless --live is explicitly selected. An isolated SQLite snapshot
is used even with --live; neither mode writes a developer's business database.
"""

import argparse
import asyncio
import json
import tempfile
import time
from datetime import date
from pathlib import Path

from diabetes_platform.agents.data_agent import DataAgent
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.domain.analytics.planning import draft_query
from diabetes_platform.infrastructure.analytics.metadata import MetadataIndex
from diabetes_platform.infrastructure.analytics.store import (
    AnalyticsRepository,
    write_snapshot,
)
from diabetes_platform.infrastructure.llm.gateway import LLMGateway
from diabetes_platform.infrastructure.retrieval.managed import (
    EmbeddingClient,
    VectorIndex,
)
from diabetes_platform.schemas.analytics import AnalyticsQuery, NaturalQuery


async def evaluate(settings, directory, cases):
    url = "sqlite:///" + (directory / "evaluation.sqlite").as_posix()
    rows = json.loads((ROOT / "data/demo_daily.json").read_text(encoding="utf-8"))
    write_snapshot(
        url,
        rows,
        "synthetic_demo",
        date(2026, 10, 22),
        "专项评测隔离合成快照，无真实患者",
    )
    # The planning/SQL suite deliberately isolates embedding-method quality.
    settings.embedding_model = ""
    settings.qdrant_url = settings.elasticsearch_url = settings.tei_base_url = (
        settings.tei_large_url
    ) = ""
    vectors = VectorIndex(settings, EmbeddingClient(settings))
    repo = AnalyticsRepository(url)
    index = MetadataIndex(settings, vectors, repo)
    gateway = LLMGateway(settings)
    agent = DataAgent(repo, index, gateway, settings.mode, settings)
    results = []
    try:
        await index.start()
        for case in cases:
            started = time.perf_counter()
            report = {"id": case["id"], "status": "passed"}
            try:
                plan = await draft_query(
                    NaturalQuery(
                        question=case["question"],
                        reference_date=case["reference_date"],
                        metadata_method="bm25",
                    ),
                    repo,
                    index,
                    gateway,
                    settings.mode,
                )
                report["plan_status"] = plan["status"]
                if plan["status"] != case["status"]:
                    raise AssertionError("planning_status")
                if case.get("expected"):
                    if any(
                        plan["plan"][key] != value
                        for key, value in case["expected"].items()
                    ):
                        raise AssertionError("planning_fields")
                    query = AnalyticsQuery.model_validate(plan["plan"])
                    data = await agent.run(query)
                    selected = [
                        row
                        for row in rows
                        if query.start.isoformat()
                        <= row["day"]
                        <= query.end.isoformat()
                        and (query.channel is None or query.channel == row["channel"])
                        and (
                            query.age_band is None or query.age_band == row["age_band"]
                        )
                    ]
                    sums = {}
                    for row in selected:
                        label = (
                            row[query.group_by] if query.group_by != "none" else "全部"
                        )
                        item = sums.setdefault(
                            label, {"screenings": 0, "marked": 0, "followups": 0}
                        )
                        for name in item:
                            item[name] += row[name]
                    expected = {}
                    if not selected and query.group_by == "none":
                        expected["全部"] = None
                    for label, item in sums.items():
                        numerator, denominator = {
                            "mark_rate": ("marked", "screenings"),
                            "followup_rate": ("followups", "marked"),
                        }.get(query.metric, (query.metric, None))
                        expected[label] = (
                            item[numerator] / item[denominator]
                            if denominator and item[denominator]
                            else None
                            if denominator
                            else item[numerator]
                        )
                    actual = {
                        row.get("label", "全部"): row["value"] for row in data["rows"]
                    }
                    if actual != expected:
                        raise AssertionError("independent_aggregate_mismatch")
                    report.update(
                        execution="passed",
                        explain=data["explain"],
                        workflow_nodes=len(data["workflow"]),
                        rows=len(data["rows"]),
                    )
                    # Type purity and relevance have separate, inspectable metrics.
                    recalled = await index.recall_kind(
                        query.question, [], "metric", "bm25", warehouse=True
                    )
                    report["metric_recall_at_20"] = any(
                        item["metadata"]["name"] == query.metric for item in recalled
                    )
                else:
                    report["questions"] = plan["questions"]
            except Exception as error:
                report.update(status="failed", failure=type(error).__name__)
            report["seconds"] = round(time.perf_counter() - started, 3)
            results.append(report)
    finally:
        await index.close()
        await vectors.close()
        await repo.aclose()
    retrieval = [
        row["metric_recall_at_20"] for row in results if "metric_recall_at_20" in row
    ]
    return {
        "status": "passed"
        if all(row["status"] == "passed" for row in results)
        else "failed",
        "mode": settings.mode,
        "scope": "isolated_synthetic_question_planning_typed_BM25_and_warehouse_SQL; not_clinical_quality_or_embedding_benchmark",
        "cases": len(results),
        "passed": sum(row["status"] == "passed" for row in results),
        "metric_recall_at_20": sum(retrieval) / len(retrieval) if retrieval else None,
        "results": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument(
        "--output", default="artifacts/query-workflow-upgrade/evaluation.json"
    )
    args = parser.parse_args()
    settings = Settings(
        mode="live" if args.live else "demo", env_file=None if args.live else False
    )
    cases = json.loads(
        (ROOT / "data/evaluation/analytics_cases.json").read_text(encoding="utf-8")
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="diabetes-query-evaluation-") as temp:
        report = asyncio.run(
            evaluate(settings, Path(temp), cases[: args.limit] if args.limit else cases)
        )
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "results"},
            ensure_ascii=False,
        )
    )
    raise SystemExit(0 if report["status"] == "passed" else 1)
