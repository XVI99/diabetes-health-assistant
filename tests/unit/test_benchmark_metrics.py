import math
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.benchmark_metrics import (
    latency_summary,
    paired_cluster_interval,
    percentile,
    retrieval_scores,
)
from scripts.benchmark_retrieval import prepare_snapshot, summarize


def test_nearest_rank_percentile_is_not_the_mean_or_interpolated_value():
    assert percentile(list(range(1, 101)), 0.95) == 95
    assert percentile([1, 2, 3], 0.95) == 3
    report = latency_summary([1, 2, 3, 100])
    assert report["p95"] == 100 and report["mean"] == 26.5


@pytest.mark.parametrize("values", [[], [math.nan], [math.inf], [-1]])
def test_invalid_latency_samples_are_rejected(values):
    with pytest.raises(ValueError):
        percentile(values, 0.95)


def test_recall_uses_all_gold_ids_and_deduplicates_results():
    scores = retrieval_scores(["a", "a", "b", "c", "d", "e"], ["a", "z"])
    assert scores["recall_at_5"] == 0.5
    assert scores["hit_at_5"] == 1
    assert scores["mrr_at_5"] == 1
    assert scores["retrieved"] == 5
    assert retrieval_scores(["wrong"], ["a"])["recall_at_5"] == 0
    with pytest.raises(ValueError):
        retrieval_scores(["a"], [])


def test_paired_comparison_keeps_failures_in_the_denominator_and_clusters_paraphrases():
    rows = []
    names = (
        "bm25",
        "bge_m3",
        "rrf_without_hyde",
        "rrf_with_hyde",
        "enhanced_rerank",
        "dynamic_evidence",
    )
    for index in range(4):
        row = {"cluster": "topic-" + str(index // 2), "variants": {}}
        for name in names:
            ids = ["gold"] if name == "bm25" or index < 2 else []
            row["variants"][name] = {"scores": retrieval_scores(ids, ["gold"])}
        rows.append(row)
    result = summarize(rows)
    assert result["bm25"]["recall_at_5"] == 1
    assert result["enhanced_rerank"]["recall_at_5"] == 0.5
    interval = paired_cluster_interval(rows, "bm25", "enhanced_rerank", repeats=100)
    assert interval["clusters"] == 2 and interval["upper"] <= 0


def test_existing_retrieval_cases_are_frozen_with_exact_card_labels(tmp_path):
    root = Path(__file__).resolve().parents[2]
    args = Namespace(
        corpus=root / "doc/配套数据/扩展数据_v2/knowledge/knowledge_drafts.json",
        cases=root / "doc/配套数据/扩展数据_v2/knowledge/retrieval_cases_40.jsonl",
        output=tmp_path / "new-run",
    )
    documents, cases, manifest = prepare_snapshot(args)
    assert len(documents) == 10 and len(cases) == 40
    assert manifest["source_card_clusters"] == 10
    assert manifest["rerank_top5_is_before_dynamic_cutoff"]
    assert (args.output / "manifest.json").exists()
    with pytest.raises(FileExistsError):
        prepare_snapshot(args)
