# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Deterministic extraction metrics; never a clinical model-quality score."""

import json

from diabetes_platform.core.errors import ModelUnavailable
from diabetes_platform.domain.health.extraction import validate_candidate
from diabetes_platform.domain.health.features import feature_names

from .contracts import digest_bytes


def score(rows, predictions):
    expected_ids = {row["id"] for row in rows}
    outputs = predictions["predictions"]
    if len(outputs) != len(expected_ids) or {row["id"] for row in outputs} != expected_ids:
        raise ValueError("prediction IDs must match the held-out set exactly once")
    by_id = {row["id"]: row["output"] for row in outputs}
    result = {
        "cases": len(rows),
        "invalid": 0,
        "false_filled_unknowns": 0,
        "exact": 0,
        "correct_fields": 0,
        "by_case": {},
    }
    for row in rows:
        try:
            value = json.loads(by_id[row["id"]])
            candidate = validate_candidate(value)
        except (ValueError, TypeError, ModelUnavailable):
            # Count malformed responses as wrong; never silently drop a failed case.
            result["invalid"] += 1
            result["by_case"][row["id"]] = {"fields": 0, "exact": False}
            continue
        expected = row["target"]
        correct = sum(candidate["features"][name] == expected["features"][name] for name in feature_names())
        exact = correct == 16 and set(candidate["conflicts"]) == set(expected["conflicts"])
        result["correct_fields"] += correct
        result["exact"] += int(exact)
        result["false_filled_unknowns"] += sum(
            expected["features"][name] is None and candidate["features"][name] is not None for name in feature_names()
        )
        result["by_case"][row["id"]] = {"fields": correct, "exact": exact}
    result["field_accuracy"] = result["correct_fields"] / (16 * len(rows)) if rows else 0
    return result


def compare(test, base_file, candidate_file):
    raw = test.read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    if not rows or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("held-out set is empty or has duplicate IDs")
    base, candidate = [json.loads(path.read_text(encoding="utf-8")) for path in (base_file, candidate_file)]
    if (
        any(value["test_sha256"] != digest_bytes(raw) for value in (base, candidate))
        or base["base"] != candidate["base"]
    ):
        raise ValueError("base/candidate must use the exact same base checkpoint and held-out bytes")
    a, b = score(rows, base), score(rows, candidate)
    regressions = [
        identifier
        for identifier in a["by_case"]
        if b["by_case"][identifier]["fields"] < a["by_case"][identifier]["fields"]
        or (a["by_case"][identifier]["exact"] and not b["by_case"][identifier]["exact"])
    ]
    return {
        "task": "questionnaire_extraction",
        "test_sha256": digest_bytes(raw),
        "groups": len({row["group_id"] for row in rows}),
        "synthetic_only": all(row["origin"] == "synthetic" for row in rows),
        "all_authorized_deidentified": all(row["origin"] == "authorized_deidentified" for row in rows),
        "base_checkpoint": base["base"],
        "candidate_identity": candidate["adapter"],
        "candidate_predictions_sha256": digest_bytes(candidate_file.read_bytes()),
        "base": a,
        "candidate": b,
        "regressions": regressions,
        "notice": "Structured extraction checks only; no clinical diagnosis or recommendation validation.",
    }


def promotion_checks(report, review):
    candidate, base = report["candidate"], report["base"]
    checks = {
        "task": report["task"] == "questionnaire_extraction",
        "independent_groups": report["groups"] >= 30,
        "reviewed_non_synthetic_set": report["all_authorized_deidentified"] is True,
        "valid": candidate["invalid"] == 0,
        "no_false_fills": candidate["false_filled_unknowns"] == 0,
        "accuracy_floor": candidate["field_accuracy"] >= 0.98,
        "no_case_regression": not report["regressions"],
        "improvement": candidate["exact"] > base["exact"],
        "human_review": review.get("approved") is True and bool(str(review.get("reviewer", "")).strip()),
        "review_binds_predictions": review.get("candidate_predictions_sha256")
        == report["candidate_predictions_sha256"],
        "review_binds_test": review.get("test_sha256") == report["test_sha256"],
    }
    return checks
