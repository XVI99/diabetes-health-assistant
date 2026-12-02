"""Small synthetic contracts; these tests do not establish real model quality."""

import json
import shutil

import joblib
import numpy as np
import pandas as pd
import pytest

from diabetes_platform.domain.health.features import FIELD_RULES, feature_names
from diabetes_platform.infrastructure.ml.predictor import Predictor
from scripts.train_classifier import (
    choose_threshold,
    compare_runs,
    grouped_split,
    load_dataset,
    make_models,
    score,
    train,
)


def synthetic_frame(rows=500):
    rng = np.random.default_rng(50)
    values = {
        name: rng.integers(low, high + 1, rows)
        if integer
        else rng.uniform(low, high, rows)
        for name, _label, low, high, integer in FIELD_RULES
    }
    frame = pd.DataFrame(values, columns=feature_names())
    frame["Diabetes_binary"] = (
        frame["HighBP"] + frame["HighChol"] + (frame["BMI"] > 45)
        + rng.integers(0, 2, rows)
    ) >= 2
    frame["Diabetes_binary"] = frame["Diabetes_binary"].astype(int)
    return frame


def test_duplicate_features_even_with_conflicting_labels_never_cross_partitions():
    frame = synthetic_frame()
    duplicate = frame.iloc[:50].copy()
    duplicate["Diabetes_binary"] = 1 - duplicate["Diabetes_binary"]
    frame = pd.concat([frame, duplicate], ignore_index=True)
    x, y = frame[feature_names()], frame["Diabetes_binary"]
    first, groups = grouped_split(x, y)
    second, _ = grouped_split(x, y)
    seen = set()
    for name, indices in first.items():
        assert np.array_equal(indices, second[name])
        these = set(groups[indices])
        assert not these & seen
        seen |= these
    for source, clone in zip(range(50), range(500, 550)):
        assert groups[source] == groups[clone]
    assert sorted(np.concatenate(list(first.values()))) == list(range(len(frame)))


def test_scaler_fits_training_rows_only():
    frame = synthetic_frame()
    x, y = frame[feature_names()], frame["Diabetes_binary"]
    split, _ = grouped_split(x, y)
    model = make_models(2026)["logistic_baseline"]
    model.fit(x.iloc[split["train"]], y.iloc[split["train"]])
    assert np.allclose(model[0].mean_, x.iloc[split["train"]].mean().to_numpy())
    assert not np.allclose(model[0].mean_, x.mean().to_numpy())


def test_threshold_and_confusion_use_validation_rule_and_fixed_class_order():
    y = np.array([0, 0, 1, 1])
    p = np.array([0.1, 0.4, 0.35, 0.8])
    threshold = choose_threshold(y, p)
    assert threshold == 0.35
    result = score(y, p, threshold)
    assert result["confusion_matrix"] == [[1, 1], [0, 2]]
    assert result["recall"] == 1
    assert result["specificity"] == 0.5
    assert result["average_precision"] != result["pr_auc_trapezoid"]


@pytest.mark.parametrize("bad", ["missing", "nan", "fraction", "bounds", "target"])
def test_training_csv_rejects_schema_drift_instead_of_silent_cleaning(tmp_path, bad):
    frame = synthetic_frame()
    if bad == "missing":
        frame = frame.drop(columns="Income")
    elif bad == "nan":
        frame.loc[0, "BMI"] = np.nan
    elif bad == "fraction":
        frame["Age"] = frame["Age"].astype(float)
        frame.loc[0, "Age"] = 1.5
    elif bad == "bounds":
        frame.loc[0, "BMI"] = 101
    else:
        frame.loc[0, "Diabetes_binary"] = 2
    path = tmp_path / "bad.csv"
    frame.to_csv(path, index=False)
    with pytest.raises(ValueError):
        load_dataset(path)


def test_training_exports_serving_bundle_and_never_overwrites(tmp_path):
    dataset = tmp_path / "synthetic.csv"
    synthetic_frame().to_csv(dataset, index=False)
    output = tmp_path / "run"
    result = train(dataset, output, candidate_iterations=8, threads=1)
    assert result["status"] == "completed"
    assert result["feature_group_overlap"] == {
        "train_validation": 0, "train_test": 0, "validation_test": 0
    }
    assert result["serving_compatibility"]["predictor_load"] == "passed"
    frozen = json.loads((output / "selection.json").read_text(encoding="utf-8"))
    assert all("test" not in candidate for candidate in frozen["validation_candidates"].values())
    predictor = Predictor(output / "bundle")
    predictor.load()
    row = synthetic_frame().iloc[0][feature_names()].to_dict()
    assert 0 <= predictor.predict(row)["score"] <= 1
    metadata = json.loads((output / "bundle/metadata.json").read_text(encoding="utf-8"))
    assert metadata["feature_names"] == feature_names()
    assert metadata["calibrated"] is False
    assert list(joblib.load(output / "bundle/model.joblib").classes_) == [0, 1]
    cloned = tmp_path / "cloned"
    shutil.copytree(output, cloned)
    assert compare_runs(output, cloned)["status"] == "passed"
    changed = json.loads((cloned / "manifest.json").read_text(encoding="utf-8"))
    changed["candidates"]["logistic_baseline"]["test"]["recall"] += 0.01
    (cloned / "manifest.json").write_text(json.dumps(changed), encoding="utf-8")
    assert compare_runs(output, cloned)["status"] == "failed"
    with pytest.raises(FileExistsError):
        train(dataset, output, candidate_iterations=8, threads=1)
