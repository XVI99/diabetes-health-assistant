"""Recompute a frozen retrieval experiment without new inference or label edits."""

import argparse
import hashlib
import json
import math
import statistics
from pathlib import Path

from scripts.benchmark_metrics import paired_cluster_interval, retrieval_scores
from scripts.benchmark_retrieval import VARIANTS, cluster_id, gold_ids


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def analyze(directory):
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    for filename, key in (
        ("corpus.json", "frozen_corpus_sha256"),
        ("cases.jsonl", "frozen_cases_sha256"),
    ):
        if sha256(directory / filename) != manifest[key]:
            raise ValueError(f"Frozen input hash mismatch: {filename}")
    cases = [
        json.loads(line)
        for line in (directory / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rows = [
        json.loads(line)
        for line in (directory / "questions.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    expected = {case["id"]: case for case in cases}
    if (
        len(expected) != len(cases)
        or len(rows) != len(cases)
        or len(rows) != manifest["questions"]
        or {row["id"] for row in rows} != set(expected)
    ):
        raise ValueError(
            "Every frozen question must occur exactly once, including failures"
        )
    corpus = json.loads((directory / "corpus.json").read_text(encoding="utf-8"))
    known = {document["id"] for document in corpus}
    for row in rows:
        case = expected[row["id"]]
        if (
            row["question"] != case["question"]
            or row["relevant_source_ids"] != gold_ids(case)
            or row["cluster"] != cluster_id(case)
        ):
            raise ValueError("Question, gold or cluster differs from frozen case")
        if set(row["variants"]) != set(VARIANTS):
            raise ValueError("Missing retrieval variant")
        for variant in row["variants"].values():
            if not set(variant["source_ids"]) <= known:
                raise ValueError("Ranking contains a source outside the frozen corpus")
            calculated = retrieval_scores(
                variant["source_ids"], row["relevant_source_ids"]
            )
            if any(
                not math.isclose(calculated[key], variant["scores"].get(key, math.nan))
                for key in calculated
            ):
                raise ValueError("Recorded scores disagree with ranked IDs")
            variant["scores"] = calculated
    aggregate = {}
    for name in VARIANTS:
        scores = [row["variants"][name]["scores"] for row in rows]
        aggregate[name] = {
            key: statistics.mean(value[key] for value in scores)
            for key in ("hit_at_5", "recall_at_5", "mrr_at_5", "retrieved")
        }
    split_aggregate = {}
    for split in ("dev", "test"):
        selected = [row for row in rows if expected[row["id"]].get("split") == split]
        if selected:
            split_aggregate[split] = {
                "questions": len(selected),
                "clusters": len({row["cluster"] for row in selected}),
                "aggregate": {
                    name: {key: statistics.mean(row["variants"][name]["scores"][key] for row in selected)
                           for key in ("hit_at_5", "recall_at_5", "mrr_at_5", "retrieved")}
                    for name in VARIANTS
                },
            }
    comparisons = []
    for before, after in (
        ("bm25", "rrf_without_hyde"),
        ("rrf_without_hyde", "rrf_with_hyde"),
        ("rrf_with_hyde", "enhanced_rerank"),
        ("enhanced_rerank", "dynamic_evidence"),
    ):
        comparisons.append(
            {
                "before": before,
                "after": after,
                "hit_change_percentage_points": 100
                * (aggregate[after]["hit_at_5"] - aggregate[before]["hit_at_5"]),
                "recall_change_percentage_points": 100
                * (aggregate[after]["recall_at_5"] - aggregate[before]["recall_at_5"]),
                "mrr_change": aggregate[after]["mrr_at_5"]
                - aggregate[before]["mrr_at_5"],
                "lost_cases": [
                    row["id"]
                    for row in rows
                    if row["variants"][before]["scores"]["recall_at_5"]
                    > row["variants"][after]["scores"]["recall_at_5"]
                ],
                "gained_cases": [
                    row["id"]
                    for row in rows
                    if row["variants"][before]["scores"]["recall_at_5"]
                    < row["variants"][after]["scores"]["recall_at_5"]
                ],
            }
        )
    failures = []
    for row in rows:
        missing = [
            name for name in VARIANTS if row["variants"][name]["scores"]["recall_at_5"] < 1
        ]
        if missing:
            failures.append(
                {
                    "id": row["id"],
                    "cluster": row["cluster"],
                    "question": row["question"],
                    "gold": row["relevant_source_ids"],
                    "missed_at": missing,
                    "missing_gold_by_variant": {
                        name: sorted(set(row["relevant_source_ids"]) - set(row["variants"][name]["source_ids"]))
                        for name in missing
                    },
                    "rankings": {
                        name: row["variants"][name]["source_ids"] for name in VARIANTS
                    },
                    "review_required": True,
                }
            )
    return {
        "mode": "historical_frozen_result_reanalysis_no_new_inference",
        "questions": len(rows),
        "clusters": len({row["cluster"] for row in rows}),
        "input_hashes_verified": True,
        "questions_sha256": sha256(directory / "questions.jsonl"),
        "metric_definition": {
            "hit_at_5": "at least one gold source in five unique source IDs",
            "recall_at_5": "fraction of ALL gold sources found",
            "all_cases_single_gold": all(len(gold_ids(case)) == 1 for case in cases),
            "single_gold_equality": "HitRate and Recall coincide only on single-gold questions; multiple-gold questions retain all relevant sources in the recall denominator",
            "level": "source_document_not_chunk",
            "dynamic_evidence": "variable-length final evidence, reported independently of fixed pre-cutoff Top-5",
        },
        "aggregate": aggregate,
        "by_split": split_aggregate,
        "independent_human_review": manifest.get("independent_human_review", False),
        "label_origin": manifest.get("label_origin", "legacy_tutorial_author_labels"),
        "ordered_stage_comparisons": comparisons,
        "baseline_to_rerank_cluster_interval": paired_cluster_interval(
            rows, "bm25", "enhanced_rerank"
        ),
        "stage_failure_ids": [
            row["id"] for row in rows if not row["real_stages_completed"]
        ],
        "failure_cases": failures,
        "limits": [
            "Reanalysis of old results, not a current-version retrieval rerun",
            "Source-grounded author labels are not an independent medical benchmark",
            "Ordered stage differences depend on this pipeline; they are not additive universal component contributions",
            "Dynamic evidence has variable length and must not be mixed with fixed Top-5 before cutoff",
            "Do not replace nonpositive gains with target resume numbers",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = analyze(args.run)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {
                "questions": result["questions"],
                "aggregate": result["aggregate"],
                "failure_cases": len(result["failure_cases"]),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
