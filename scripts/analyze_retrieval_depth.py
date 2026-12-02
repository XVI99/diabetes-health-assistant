"""Explain frozen real rankings and calibrate dynamic selection on dev only."""

import argparse
import itertools
import json
import statistics
from pathlib import Path
from types import SimpleNamespace

from diabetes_platform.domain.knowledge.service import dynamic_top_k
from scripts.benchmark_metrics import paired_cluster_interval, retrieval_scores
from scripts.experiment_retrieval_language import VARIANTS, digest, write_json


def summarize(rows, arm, name, split=None):
    selected = [
        row["arms"][arm]["variants"][name]
        for row in rows
        if split is None or row["split"] == split
    ]
    if not selected:
        return {"cases": 0}
    return {
        "cases": len(selected),
        **{
            key: statistics.mean(v["scores"][key] for v in selected)
            for key in ("recall_at_5", "hit_at_5", "mrr_at_5")
        },
        "mean_chunks": statistics.mean(len(v["chunk_ids"]) for v in selected),
    }


def apply_policy(row, arm, parameters):
    ranking = row["arms"][arm]["variants"]["rerank"]["candidate_ranking"]
    # Replay actual measured scores, not new/fabricated model scores.
    selected = dynamic_top_k(
        [{**item, "id": item["chunk_id"]} for item in ranking],
        SimpleNamespace(**parameters),
    )
    sources = list(dict.fromkeys(item["source_id"] for item in selected))
    return {
        "source_ids": sources[:5],
        "chunk_ids": [item["id"] for item in selected],
        "scores": retrieval_scores(sources, row["relevant_source_ids"]),
    }


def analyze(run, output):
    source_report = json.loads((run / "report.json").read_text(encoding="utf-8"))
    if source_report["status"] != "passed":
        raise ValueError("Cannot analyze an incomplete model experiment")
    rows = [
        json.loads(line)
        for line in (run / "questions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    pairs = {
        p["id"]: p for p in json.loads((run / "pairs.json").read_text(encoding="utf-8"))
    }
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    if (
        digest(run / "questions.jsonl")
        != source_report["phases"][1]["report"]["output_sha256"]
    ):
        raise ValueError("Measured ranking outputs changed")
    output.mkdir(parents=True, exist_ok=False)
    errors, contrasts = [], []
    for row in rows:
        for arm in ("original", "english"):
            variants = row["arms"][arm]["variants"]
            gold = set(row["relevant_source_ids"])
            losses = []
            # BM25/vector are parallel alternatives. Only compare actual
            # sequential stages for a "lost here" diagnosis.
            union = set(variants["bm25"]["gold_document_ranks"]) & {
                item["source_id"]
                for name in ("bm25", "bge_m3")
                for item in variants[name]["candidate_ranking"]
            }
            present = union
            for stage in ("rrf", "rerank", "dynamic_evidence"):
                current = set(variants[stage]["source_ids"]) & gold
                missing = present - current
                if missing:
                    losses.append(
                        {
                            "stage": stage,
                            "gold_ids_lost_from_top5": sorted(missing),
                            "ranks": variants[stage]["gold_document_ranks"],
                        }
                    )
                present = current
            if gold - union:
                losses.insert(
                    0, {"stage": "recall", "not_recalled": sorted(gold - union)}
                )
            errors.append(
                {
                    "id": row["id"],
                    "split": row["split"],
                    "category": row["group_id"],
                    "arm": arm,
                    "question": pairs[row["id"]][arm + "_question"],
                    "gold": sorted(gold),
                    "losses": losses,
                    "stage_gold_ranks": {
                        name: variants[name]["gold_document_ranks"] for name in VARIANTS
                    },
                    "supporting_headings": pairs[row["id"]].get(
                        "supporting_headings", {}
                    ),
                }
            )
            contrasts.append(
                {
                    "id": row["id"],
                    "arm": arm,
                    "split": row["split"],
                    "category": row["group_id"],
                    "rerank_minus_bm25_recall": variants["rerank"]["scores"][
                        "recall_at_5"
                    ]
                    - variants["bm25"]["scores"]["recall_at_5"],
                    "dynamic_minus_rerank_recall": variants["dynamic_evidence"][
                        "scores"
                    ]["recall_at_5"]
                    - variants["rerank"]["scores"]["recall_at_5"],
                }
            )

    grid = []
    for maximum, gap, ratio, minimum in itertools.product(
        (2, 4, 6), (0.25, 0.5, 1.0), (0.5, 1.0), (0.0, 0.05)
    ):
        parameters = {
            "rerank_min_top_k": 1,
            "rerank_max_top_k": maximum,
            "rerank_gap_abs": gap,
            "rerank_gap_ratio": ratio,
            "rerank_min_score": minimum,
        }
        # Tune ONLY original-language dev rows. English test outputs are not
        # used to decide thresholds. Maximize Recall@5, then prefer fewer chunks.
        values = [
            apply_policy(row, "original", parameters)
            for row in rows
            if row["split"] == "dev"
        ]
        grid.append(
            {
                "parameters": parameters,
                "dev_recall_at_5": statistics.mean(
                    v["scores"]["recall_at_5"] for v in values
                ),
                "dev_mean_chunks": statistics.mean(len(v["chunk_ids"]) for v in values),
            }
        )
    grid.sort(
        key=lambda v: (
            -v["dev_recall_at_5"],
            v["dev_mean_chunks"],
            json.dumps(v["parameters"], sort_keys=True),
        )
    )
    chosen = grid[0]
    for row in rows:
        for arm in ("original", "english"):
            row["arms"][arm]["variants"]["calibrated_dynamic"] = apply_policy(
                row, arm, chosen["parameters"]
            )
    metrics = {
        arm: {
            split: {
                name: summarize(rows, arm, name, None if split == "all" else split)
                for name in (*VARIANTS, "calibrated_dynamic")
            }
            for split in ("all", "dev", "test")
        }
        for arm in ("original", "english")
    }
    by_type = {}
    for category in sorted({r["group_id"] for r in rows}):
        category_rows = [r for r in rows if r["group_id"] == category]
        by_type[category] = {
            name: summarize(category_rows, "original", name)
            for name in (*VARIANTS, "calibrated_dynamic")
        }
    paired = [
        {"cluster": row["group_id"], "variants": row["arms"]["original"]["variants"]}
        for row in rows
        if row["split"] == "test"
    ]
    interval = paired_cluster_interval(paired, "dynamic_evidence", "calibrated_dynamic")
    report = {
        "status": "completed",
        "input_sha256": {
            name: digest(run / name)
            for name in (
                "manifest.json",
                "pairs.json",
                "questions.jsonl",
                "report.json",
            )
        },
        "model_fingerprints": manifest["models"],
        "metrics": metrics,
        "by_category": by_type,
        "calibration": {
            "selected": chosen,
            "grid_candidates": len(grid),
            "selection": "original_dev_only_max_recall_then_min_evidence_chunks",
            "heldout_paired_cluster_interval": interval,
            "applied_to_production_defaults": False,
        },
        "paired_question_changes": contrasts,
        "loss_case_count": sum(bool(r["losses"]) for r in errors),
        "limits": [
            "Small authored source-document gold, not independently reviewed exact supporting chunks",
            "Calibration is offline replay of real rerank scores, not another model inference",
            "No claim that all extra stages monotonically improve recall",
            "Topic groups are descriptive and small; confidence intervals are not clinical validation",
            "Source-level deduplication before k is deliberate; chunk-level metrics differ",
            "Dynamic selection threshold scores are not calibrated probabilities",
            "Production defaults are unchanged pending larger independent evaluation",
        ],
    }
    write_json(output / "rank-losses.json", errors)
    write_json(output / "calibration-dev-grid.json", grid)
    write_json(output / "calibrated-questions.json", rows)
    write_json(output / "report.json", report)
    print(
        json.dumps(
            {
                "status": report["status"],
                "original_test": metrics["original"]["test"],
                "chosen_dev_policy": chosen,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    analyze(args.run, args.output)
