"""Small auditable metric definitions shared by the performance experiments."""

import math
import random
import statistics


def percentile(values, probability):
    """Nearest-rank percentile: sorted(values)[ceil(p * n) - 1]."""
    if not values or not 0 < probability <= 1:
        raise ValueError("A percentile requires samples and 0 < p <= 1")
    if any(not math.isfinite(value) or value < 0 for value in values):
        raise ValueError("Latency samples must be finite and nonnegative")
    return sorted(values)[math.ceil(probability * len(values)) - 1]


def latency_summary(samples):
    return {
        "count": len(samples),
        "unit": "milliseconds",
        "percentile_method": "nearest_rank_ceil_p_times_n",
        "mean": statistics.mean(samples),
        "p50": percentile(samples, 0.5),
        "p95": percentile(samples, 0.95),
        "p99": percentile(samples, 0.99),
        "max": max(samples),
    }


def retrieval_scores(ranked_ids, relevant_ids, k=5):
    """Recall uses all gold IDs; repeated results cannot inflate the numerator."""
    relevant = set(relevant_ids)
    if not relevant or k < 1:
        raise ValueError("At least one gold source and a positive k are required")
    unique = list(dict.fromkeys(ranked_ids))
    top = unique[:k]
    hits = len(set(top) & relevant)
    first = next(
        (i for i, identifier in enumerate(top, 1) if identifier in relevant), None
    )
    return {
        f"recall_at_{k}": hits / len(relevant),
        f"hit_at_{k}": int(hits > 0),
        f"mrr_at_{k}": 1 / first if first else 0,
        "retrieved": len(top),
    }


def paired_cluster_interval(rows, baseline, enhanced, *, repeats=5000, seed=20261024):
    """Bootstrap source-card clusters, keeping related paraphrases together."""
    groups = {}
    for row in rows:
        delta = (
            row["variants"][enhanced]["scores"]["recall_at_5"]
            - row["variants"][baseline]["scores"]["recall_at_5"]
        )
        groups.setdefault(row["cluster"], []).append(delta)
    if not groups:
        raise ValueError("No paired rows")
    clusters = list(groups.values())
    generator = random.Random(seed)
    differences = []
    for _ in range(repeats):
        values = [
            value
            for group in generator.choices(clusters, k=len(clusters))
            for value in group
        ]
        differences.append(statistics.mean(values))
    ordered = sorted(differences)
    return {
        "method": "paired_source_card_cluster_bootstrap",
        "clusters": len(clusters),
        "resamples": repeats,
        "seed": seed,
        "lower": ordered[math.ceil(0.025 * repeats) - 1],
        "upper": ordered[math.ceil(0.975 * repeats) - 1],
    }
