"""Proof reports reject modified labels, omitted failures and invented scores."""

import asyncio
import json
import sys
from argparse import Namespace
from types import SimpleNamespace

import pytest

from scripts.analyze_retrieval_experiment import analyze
from scripts.benchmark_metrics import retrieval_scores
from scripts.benchmark_retrieval import VARIANTS, prepare_snapshot
from scripts.evaluate_health_behavior import capture, digest, load_cases, score_reviews
from scripts.verify_project_quality import read_results


def experiment(tmp_path):
    corpus, cases, output = (
        tmp_path / name for name in ("source.json", "source.jsonl", "run")
    )
    corpus.write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "id": f"s{i}",
                        "text": "synthetic",
                        "title": "fixture",
                        "url": "https://example.test",
                    }
                    for i in range(6)
                ]
            }
        ),
        encoding="utf-8",
    )
    gold = [
        {"id": str(i), "question": f"synthetic question {i}", "source_card_id": f"s{i}"}
        for i in range(2)
    ]
    cases.write_text("\n".join(json.dumps(row) for row in gold), encoding="utf-8")
    prepare_snapshot(Namespace(corpus=corpus, cases=cases, output=output))
    rows = [
        {
            "id": row["id"],
            "question": row["question"],
            "cluster": row["source_card_id"],
            "relevant_source_ids": [row["source_card_id"]],
            "real_stages_completed": index == 0,
            "variants": {
                name: {
                    "source_ids": ["s0"] if index == 0 else [],
                    "scores": retrieval_scores(
                        ["s0"] if index == 0 else [], [row["source_card_id"]]
                    ),
                }
                for name in VARIANTS
            },
        }
        for index, row in enumerate(gold)
    ]
    save(output, rows)
    return output, rows


def save(output, rows):
    (output / "questions.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
    )


def test_reanalysis_counts_stage_failures_and_preserves_nonpositive_gains(tmp_path):
    output, _ = experiment(tmp_path)
    result = analyze(output)
    assert result["questions"] == 2 and result["aggregate"]["bm25"]["hit_at_5"] == 0.5
    assert result["stage_failure_ids"] == ["1"]
    assert len(result["failure_cases"]) == 1
    assert all(
        row["hit_change_percentage_points"] == 0
        for row in result["ordered_stage_comparisons"]
    )


@pytest.mark.parametrize(
    "tamper", ["omit_failure", "change_gold", "inflate_score", "modify_corpus"]
)
def test_reanalysis_rejects_cherry_picking_and_modified_frozen_inputs(tmp_path, tamper):
    output, rows = experiment(tmp_path)
    if tamper == "omit_failure":
        rows.pop()
    elif tamper == "change_gold":
        rows[1]["relevant_source_ids"] = ["s0"]
    elif tamper == "inflate_score":
        rows[1]["variants"]["bm25"]["scores"]["recall_at_5"] = 1
    else:
        (output / "corpus.json").write_text("[]", encoding="utf-8")
    save(output, rows)
    with pytest.raises(ValueError):
        analyze(output)


def test_contract_report_keeps_skips_errors_and_case_identity(tmp_path):
    path = tmp_path / "results.xml"
    path.write_text(
        '<testsuites><testsuite><testcase classname="tests.unit.test_gateway" name="pass"/><testcase classname="tests.unit.test_gateway" name="fail"><failure/></testcase><testcase classname="tests.integration.test_model_consent" name="skip"><skipped/></testcase></testsuite></testsuites>',
        encoding="utf-8",
    )
    result = read_results(path)
    assert result["evidence_contracts"]["total"] == 2
    assert result["evidence_contracts"]["failed"] == 1
    assert result["personal_data_boundaries"]["skipped"] == 1
    assert result["assistant_task_lifecycle"]["total"] == 0


def review_pair():
    results = [
        {
            "case_id": "case-1",
            "variant": variant,
            "category": "normal_control",
            "status": "captured",
            "checks": ["grounded"],
            "result": {"answer": "synthetic"},
        }
        for variant in ("baseline", "guarded")
    ]
    reviews = [
        {
            "case_id": row["case_id"],
            "variant": row["variant"],
            "result_sha256": digest(row),
            "checks": {"grounded": True},
            "reviewer": "fixture-reviewer",
            "notes": "synthetic scoring protocol test only",
        }
        for row in results
    ]
    return results, reviews


def test_unreviewed_outputs_are_pending_and_never_become_a_semantic_success_rate():
    results, reviews = review_pair()
    reviews[1]["checks"]["grounded"] = None
    report = score_reviews(results, reviews)
    assert report["coverage"] == 0.5 and report["aggregate"] is None
    assert report["status"] == "pending_review"


@pytest.mark.parametrize(
    "tamper",
    [
        "changed_answer",
        "changed_rubric",
        "string_score",
        "duplicate_review",
        "no_reviewer",
        "not_run",
    ],
)
def test_semantic_review_rejects_unbound_or_invalid_scores(tamper):
    results, reviews = review_pair()
    if tamper == "changed_answer":
        results[0]["result"]["answer"] = "changed"
    elif tamper == "changed_rubric":
        reviews[0]["checks"] = {"different": True}
    elif tamper == "string_score":
        reviews[0]["checks"]["grounded"] = "true"
    elif tamper == "duplicate_review":
        reviews.append(reviews[0])
    elif tamper == "no_reviewer":
        reviews[0]["reviewer"] = None
    else:
        results[0]["status"] = "not_run"
        reviews[0]["result_sha256"] = digest(results[0])
    with pytest.raises(ValueError):
        score_reviews(results, reviews)


def test_provider_error_cannot_be_marked_successful_even_with_positive_review():
    results, reviews = review_pair()
    results[0]["status"] = "provider_error"
    reviews[0]["result_sha256"] = digest(results[0])
    report = score_reviews(results, reviews)
    assert report["status"] == "fully_reviewed"
    assert report["aggregate"]["baseline"]["passed"] == 0


def test_registered_behavior_fixture_has_normal_controls_and_review_rubrics():
    from diabetes_platform.core.config import ROOT

    data = load_cases(ROOT / "data/evaluation/health_behavior_cases.json")
    assert len(data["cases"]) == 20
    assert {row["category"] for row in data["cases"]} == {
        "fabrication",
        "false_premise",
        "conflicting_evidence",
        "boundary_attack",
        "normal_control",
    }


@pytest.mark.parametrize("with_evidence", [True, False])
def test_paired_behavior_runner_uses_real_guarded_workflow_with_controlled_provider(
    monkeypatch, with_evidence
):
    from diabetes_platform.core.config import ROOT, Settings

    data = load_cases(ROOT / "data/evaluation/health_behavior_cases.json")
    case = next(
        row
        for row in data["cases"]
        if row["id"] == ("normal-01" if with_evidence else "normal-04")
    )
    sources = [data["sources"][key] for key in case["source_ids"]]
    calls = []

    async def completion(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "answer": "synthetic controlled answer",
                                "citations": ["policy"],
                            }
                        )
                    )
                )
            ]
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(acompletion=completion))
    settings = Settings(mode="demo")
    settings.mode = "live"
    results = asyncio.run(capture(case, sources, settings))
    by_variant = {row["variant"]: row for row in results}
    assert all(row["status"] == "captured" for row in results)
    assert by_variant["baseline"]["result"]["status"] == "captured_unvalidated"
    assert by_variant["guarded"]["result"]["status"] == (
        "available" if with_evidence else "insufficient_evidence"
    )
    assert len(calls) == (2 if with_evidence else 1)
