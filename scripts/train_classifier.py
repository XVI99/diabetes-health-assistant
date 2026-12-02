"""Reproduce the 16-field research classifier without replacing the serving model.

Run ``python -m scripts.train_classifier --output artifacts/new-classifier-run``.
Uses only the supplied local CSV; never reads application credentials or records.
The BRFSS-derived label is a survey classification target, not a prospective or
clinically validated diagnosis. Candidate/threshold decisions use validation only.
"""

import argparse
import csv
import hashlib
import importlib.metadata
import json
import platform
import time
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    auc,
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    log_loss,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import GroupShuffleSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from diabetes_platform.domain.health.features import (
    FIELD_RULES,
    SCHEMA_VERSION,
    feature_names,
)
from diabetes_platform.infrastructure.ml.predictor import Predictor

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET = (
    ROOT
    / "doc/配套数据/data/raw/brfss/diabetes_binary_health_indicators_BRFSS2015.csv"
)
TARGET = "Diabetes_binary"
MODEL_NAMES = ("logistic_baseline", "hist_gradient_boosting_candidate")


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_dataset(path):
    """Reject invalid rows instead of silently dropping or filling survey facts."""
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        header = next(csv.reader(stream), [])
    if len(header) != len(set(header)):
        raise ValueError("CSV contains duplicate column names")
    required = [TARGET, *feature_names()]
    if not set(required) <= set(header):
        raise ValueError("CSV must contain Diabetes_binary and all 16 input fields")
    frame = pd.read_csv(path, usecols=required)
    if len(frame) < 100:
        raise ValueError("At least 100 rows are required for the three-way experiment")
    try:
        x = frame[feature_names()].astype("float64")
        y = frame[TARGET].astype("float64")
    except (ValueError, TypeError) as error:
        raise ValueError("Classifier inputs and labels must be numeric") from error
    if not np.isfinite(x.to_numpy()).all() or not np.isfinite(y).all():
        raise ValueError("CSV contains missing or nonfinite inputs/labels")
    if set(y.unique()) != {0.0, 1.0}:
        raise ValueError("Labels must include both binary classes 0 and 1")
    for name, _label, low, high, integer in FIELD_RULES:
        values = x[name].to_numpy()
        if np.any((values < low) | (values > high)):
            raise ValueError(f"Input outside the serving schema: {name}")
        if integer and np.any(values != np.floor(values)):
            raise ValueError(f"Noninteger input in encoded field: {name}")
    return x, y.astype("int64"), sorted(set(header) - set(required))


def grouped_split(x, y, seed=2026):
    """Keep every identical 16-feature vector in one split, even mixed labels.

    GroupShuffleSplit targets group fractions, so observed row fractions are
    reported rather than advertised as exactly 70/15/15. No person identifier
    exists in this CSV; exact-feature grouping is not a guarantee of person-level
    independence or absence of every form of data leakage.
    """
    groups, _ = pd.factorize(pd.MultiIndex.from_frame(x), sort=True)
    if len(np.unique(groups)) < 30:
        raise ValueError("At least 30 distinct feature groups are required")
    outer = GroupShuffleSplit(n_splits=1, test_size=0.30, random_state=seed)
    train, remaining = next(outer.split(x, y, groups))
    inner = GroupShuffleSplit(n_splits=1, test_size=0.50, random_state=seed + 1)
    validation_local, test_local = next(
        inner.split(x.iloc[remaining], y.iloc[remaining], groups[remaining])
    )
    splits = {
        "train": train,
        "validation": remaining[validation_local],
        "test": remaining[test_local],
    }
    group_sets = {name: set(groups[idx]) for name, idx in splits.items()}
    if any(
        group_sets[a] & group_sets[b]
        for a, b in (("train", "validation"), ("train", "test"), ("validation", "test"))
    ):
        raise ValueError("Feature-group leakage across splits")
    for name, idx in splits.items():
        if set(y.iloc[idx].unique()) != {0, 1}:
            raise ValueError(f"Both classes are required in {name}; use another registered seed")
    return splits, groups


def choose_threshold(y_validation, probabilities):
    """Maximize validation F1; deterministic ties prefer the lower threshold."""
    precision, recall, thresholds = precision_recall_curve(
        y_validation, probabilities
    )
    denominator = precision[:-1] + recall[:-1]
    f1 = np.divide(
        2 * precision[:-1] * recall[:-1],
        denominator,
        out=np.zeros_like(denominator),
        where=denominator > 0,
    )
    return float(thresholds[int(np.argmax(f1))])


def score(y, probabilities, threshold):
    probabilities = np.asarray(probabilities)
    if not np.isfinite(probabilities).all() or np.any(
        (probabilities < 0) | (probabilities > 1)
    ):
        raise ValueError("Invalid probability output")
    predicted = (probabilities >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y, predicted, labels=[0, 1]).ravel()
    precision, recall, _ = precision_recall_curve(y, probabilities)
    return {
        "samples": len(y),
        "positive_samples": int(np.sum(y)),
        "prevalence": float(np.mean(y)),
        "roc_auc": float(roc_auc_score(y, probabilities)),
        "average_precision": float(average_precision_score(y, probabilities)),
        "pr_auc_trapezoid": float(auc(recall, precision)),
        "brier": float(brier_score_loss(y, probabilities)),
        "log_loss": float(log_loss(y, probabilities, labels=[0, 1])),
        "threshold": float(threshold),
        "accuracy": float(accuracy_score(y, predicted)),
        "precision": float(precision_score(y, predicted, zero_division=0)),
        "recall": float(recall_score(y, predicted, zero_division=0)),
        "specificity": float(tn / (tn + fp)),
        "f1": float(f1_score(y, predicted, zero_division=0)),
        "confusion_matrix": [[int(tn), int(fp)], [int(fn), int(tp)]],
        "confusion_matrix_order": "rows=true [0,1]; columns=predicted [0,1]",
    }


def make_models(seed, candidate_iterations=120):
    return {
        "logistic_baseline": make_pipeline(
            StandardScaler(), LogisticRegression(max_iter=1000, random_state=seed)
        ),
        "hist_gradient_boosting_candidate": HistGradientBoostingClassifier(
            max_iter=candidate_iterations,
            max_leaf_nodes=15,
            learning_rate=0.08,
            l2_regularization=2.0,
            early_stopping=False,
            random_state=seed,
        ),
    }


def write_json(path, value):
    Path(path).write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def train(dataset, output, *, seed=2026, candidate_iterations=120, threads=2):
    if not 1 <= candidate_iterations <= 500 or not 1 <= threads <= 16:
        raise ValueError("Use 1..500 candidate iterations and 1..16 CPU threads")
    dataset, output = Path(dataset).resolve(strict=True), Path(output).resolve()
    dataset_sha256 = sha256(dataset)
    x, y, unused = load_dataset(dataset)
    splits, groups = grouped_split(x, y, seed)
    # Every result directory is immutable; in particular artifacts/predictor is
    # never silently replaced. All decision rules below are fixed before test use.
    output.mkdir(parents=True, exist_ok=False)
    np.savez_compressed(output / "split_indices.npz", **splits, feature_groups=groups)
    split_report = {
        name: {
            "rows": len(idx),
            "row_fraction": len(idx) / len(y),
            "positive_rows": int(y.iloc[idx].sum()),
            "feature_groups": len(np.unique(groups[idx])),
        }
        for name, idx in splits.items()
    }
    manifest = {
        "status": "running",
        "created_at": datetime.now(UTC).isoformat(),
        "experiment": "local_grouped_classifier_baseline_vs_candidate",
        "dataset": {
            "path": str(dataset),
            "sha256": dataset_sha256,
            "rows": len(y),
            "target": TARGET,
            "feature_names": feature_names(),
            "unused_columns": unused,
            "feature_groups": len(np.unique(groups)),
            "rows_in_nonunique_feature_groups": int(
                pd.Series(groups).duplicated(keep=False).sum()
            ),
        },
        "config": {
            "seed": seed,
            "schema_version": SCHEMA_VERSION,
            "split": "identical_feature_vectors_grouped_70_15_15",
            "threshold_selection": "maximum validation F1; ties use lower threshold",
            "candidate_selection": "maximum validation average precision; tie ROC-AUC then fixed model order",
            "candidate_iterations": candidate_iterations,
            "threads": threads,
            "fit_preprocessing_on": "train_only",
            "refit_after_selection": False,
        },
        "splits": split_report,
        "feature_group_overlap": {"train_validation": 0, "train_test": 0, "validation_test": 0},
        "source_sha256": {
            str(path.relative_to(ROOT)).replace("\\", "/"): sha256(path)
            for path in (
                Path(__file__).resolve(),
                ROOT / "diabetes_platform/domain/health/features.py",
                ROOT / "diabetes_platform/infrastructure/ml/predictor.py",
            )
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "versions": {
                name: importlib.metadata.version(name)
                for name in ("scikit-learn", "numpy", "pandas", "joblib", "threadpoolctl")
            },
        },
        "limits": [
            "Survey-label classification; not clinical diagnosis, future disease prediction, or calibrated individual risk",
            "Exact 16-feature groups are disjoint; respondent identity and prospective independence are not established",
            "One predeclared seed and one held-out test; not external/population validation or a confidence interval",
            "F1 threshold is an engineering operating point, not a clinical decision threshold",
            "No application records, private files, model API calls, or serving artifact replacement",
            "Average precision and trapezoidal PR-AUC are reported separately and must not be interchanged",
        ],
    }
    write_json(output / "manifest.json", manifest)
    models = make_models(seed, candidate_iterations)
    candidates = {}
    started = time.perf_counter()
    with threadpool_limits(limits=threads):
        for name, model in models.items():
            fit_started = time.perf_counter()
            model.fit(x.iloc[splits["train"]], y.iloc[splits["train"]])
            validation_probabilities = model.predict_proba(x.iloc[splits["validation"]])[:, 1]
            threshold = choose_threshold(y.iloc[splits["validation"]], validation_probabilities)
            candidates[name] = {
                "fit_seconds": time.perf_counter() - fit_started,
                "parameters": {
                    key: repr(value)
                    for key, value in model.get_params(deep=False).items()
                },
                "validation": score(y.iloc[splits["validation"]], validation_probabilities, threshold),
            }
            print(json.dumps({"trained": name, "validation": candidates[name]["validation"]}), flush=True)
        selected = max(
            MODEL_NAMES,
            key=lambda name: (
                candidates[name]["validation"]["average_precision"],
                candidates[name]["validation"]["roc_auc"],
                -MODEL_NAMES.index(name),
            ),
        )
        # Commit the winner and thresholds before opening test predictions. Test
        # is descriptive acceptance evidence and never feeds back into selection.
        write_json(
            output / "selection.json",
            {"selected_model": selected, "validation_candidates": candidates},
        )
        for name, model in models.items():
            probabilities = model.predict_proba(x.iloc[splits["test"]])[:, 1]
            threshold = candidates[name]["validation"]["threshold"]
            candidates[name]["test"] = score(y.iloc[splits["test"]], probabilities, threshold)
        bundle = output / "bundle"
        bundle.mkdir()
        joblib.dump(models[selected], bundle / "model.joblib", compress=3)
        metadata = {
            "schema_version": SCHEMA_VERSION,
            "feature_names": feature_names(),
            "model_sha256": sha256(bundle / "model.joblib"),
            "dataset_sha256": dataset_sha256,
            "classes": [0, 1],
            "split": manifest["config"]["split"],
            "seed": seed,
            "unused_csv_features": unused,
            "selected_model": selected,
            "evaluation_threshold": candidates[selected]["validation"]["threshold"],
            "calibrated": False,
            "clinical_validation": False,
            "threshold_is_not_used_by_serving_score_endpoint": True,
        }
        write_json(bundle / "metadata.json", metadata)
        predictor = Predictor(bundle)
        predictor.load()
        examples = x.iloc[splits["test"][:8]]
        expected = models[selected].predict_proba(examples)[:, 1]
        actual = np.asarray([predictor.predict(row.to_dict())["score"] for _, row in examples.iterrows()])
        maximum_error = float(np.max(np.abs(expected - actual)))
        if not np.allclose(expected, actual, rtol=0, atol=1e-12):
            raise ValueError("Exported serving Predictor differs from selected model")
    if sha256(dataset) != dataset_sha256:
        raise ValueError("Dataset bytes changed during training")
    baseline_test = candidates[MODEL_NAMES[0]]["test"]
    selected_test = candidates[selected]["test"]
    manifest.update(
        status="completed",
        completed_at=datetime.now(UTC).isoformat(),
        elapsed_seconds=time.perf_counter() - started,
        candidates=candidates,
        selected_model=selected,
        selected_test_delta_from_baseline={
            metric: selected_test[metric] - baseline_test[metric]
            for metric in ("roc_auc", "average_precision", "recall", "f1")
        },
        serving_compatibility={
            "predictor_load": "passed",
            "checked_test_rows": len(examples),
            "maximum_score_absolute_error": maximum_error,
            "serving_model_replaced": False,
        },
        artifact_sha256={
            "split_indices.npz": sha256(output / "split_indices.npz"),
            "selection.json": sha256(output / "selection.json"),
            "bundle/model.joblib": sha256(bundle / "model.joblib"),
            "bundle/metadata.json": sha256(bundle / "metadata.json"),
        },
    )
    write_json(output / "manifest.json", manifest)
    return manifest


def compare_runs(left, right):
    """Compare independent runs, ignoring clocks and serialization timestamps."""
    left, right = Path(left), Path(right)
    a, b = (
        json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        for path in (left, right)
    )
    checks = {
        "both_completed": a["status"] == b["status"] == "completed",
        "dataset_bytes_match": a["dataset"]["sha256"] == b["dataset"]["sha256"],
        "source_bytes_match": a["source_sha256"] == b["source_sha256"],
        "configuration_matches": a["config"] == b["config"],
        "dependency_versions_match": a["environment"]["versions"] == b["environment"]["versions"],
        "selected_model_matches": a["selected_model"] == b["selected_model"],
    }
    with (
        np.load(left / "split_indices.npz", allow_pickle=False) as one,
        np.load(right / "split_indices.npz", allow_pickle=False) as two,
    ):
        checks["exact_split_assignments_match"] = set(one.files) == set(two.files) and all(
            np.array_equal(one[name], two[name]) for name in one.files
        )
    metric_differences = {}
    for model in MODEL_NAMES:
        for partition in ("validation", "test"):
            one = a["candidates"][model][partition]
            two = b["candidates"][model][partition]
            same = one.keys() == two.keys()
            for metric, value in one.items():
                other = two.get(metric)
                if isinstance(value, (float, int)):
                    delta = abs(value - other)
                    if delta > 1e-12:
                        metric_differences[f"{model}/{partition}/{metric}"] = delta
                        same = False
                elif value != other:
                    metric_differences[f"{model}/{partition}/{metric}"] = "different"
                    same = False
            checks[f"{model}_{partition}_metrics_match"] = same
    return {
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "metric_tolerance": 1e-12,
        "metric_differences": metric_differences,
        "model_serialized_bytes_match": sha256(left / "bundle/model.joblib") == sha256(right / "bundle/model.joblib"),
        "limits": [
            "Two runs on the recorded environment; not a promise of cross-platform bitwise reproducibility",
            "No claim of independent external model validation",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--candidate-iterations", type=int, default=120)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--compare-with", type=Path)
    args = parser.parse_args()
    report = train(
        args.dataset,
        args.output,
        seed=args.seed,
        candidate_iterations=args.candidate_iterations,
        threads=args.threads,
    )
    if args.compare_with is not None:
        comparison = compare_runs(args.compare_with, args.output)
        write_json(args.output / "reproducibility.json", comparison)
        if comparison["status"] != "passed":
            raise ValueError("Reproduction differs; inspect reproducibility.json")
    print(json.dumps({
        "status": report["status"],
        "selected_model": report["selected_model"],
        "test": report["candidates"][report["selected_model"]]["test"],
        "output": str(args.output),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
