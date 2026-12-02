"""Depth experiments keep multi-source denominators and honest fixture provenance."""

import asyncio
import hashlib
import json
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.analyze_retrieval_experiment import analyze
from scripts.benchmark_metrics import retrieval_scores
from scripts.benchmark_retrieval import (
    VARIANTS,
    RecordedGateway,
    gold_ids,
    prepare_snapshot,
    validate_splits,
)

ROOT = Path(__file__).resolve().parents[2]


def test_source_grounded_fixture_has_real_provenance_and_heldout_multi_gold():
    corpus = json.loads((ROOT / "data/evaluation/depth_retrieval_corpus.json").read_text(encoding="utf-8"))
    cases = [json.loads(line) for line in (ROOT / "data/evaluation/depth_retrieval_cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert corpus["independent_human_review"] is False
    assert "synthetic" in corpus["label_origin"]
    assert any(len(gold_ids(case)) > 1 for case in cases)
    validate_splits(cases)
    known = {document["id"] for document in corpus["documents"]}
    for document in corpus["documents"]:
        source = ROOT / document["origin_file"]
        assert hashlib.sha256(source.read_bytes()).hexdigest() == document["origin_sha256"]
        assert document["text"] and document["status"] == "evaluation_only_not_published"
    assert all(set(gold_ids(case)) <= known for case in cases)


@pytest.mark.parametrize("field", ["group_id", "source"])
def test_heldout_split_rejects_related_group_or_gold_leakage(field):
    a = {"relevant_source_ids": ["a"], "group_id": "topic-a", "split": "dev"}
    b = {"relevant_source_ids": ["b"], "group_id": "topic-b", "split": "test"}
    if field == "group_id":
        b["group_id"] = "topic-a"
    else:
        b["relevant_source_ids"] = ["a"]
    with pytest.raises(ValueError, match="crosses dev/test"):
        validate_splits([a, b])


def test_reanalysis_preserves_partial_multi_source_recall_and_dynamic_cutoff(tmp_path):
    corpus, cases = tmp_path / "corpus.json", tmp_path / "cases.jsonl"
    corpus.write_text(json.dumps({"documents": [{"id": str(i), "text": "fixture"} for i in range(6)]}), encoding="utf-8")
    case = {"id": "multi", "question": "two sources", "relevant_source_ids": ["0", "1"], "group_id": "topic", "split": "test"}
    cases.write_text(json.dumps(case) + "\n", encoding="utf-8")
    out = tmp_path / "run"
    _, _, manifest = prepare_snapshot(Namespace(corpus=corpus, cases=cases, output=out, split="test"))
    variants = {}
    for name in VARIANTS:
        ids = ["0"] if name == "dynamic_evidence" else ["0", "1"]
        variants[name] = {"source_ids": ids, "scores": retrieval_scores(ids, case["relevant_source_ids"])}
    row = {"id": "multi", "question": case["question"], "cluster": "topic", "relevant_source_ids": case["relevant_source_ids"], "real_stages_completed": True, "variants": variants}
    (out / "questions.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    result = analyze(out)
    assert manifest["evaluation_level"] == "unique_source_document_not_chunk"
    assert result["aggregate"]["enhanced_rerank"]["recall_at_5"] == 1
    assert result["aggregate"]["dynamic_evidence"]["recall_at_5"] == 0.5
    assert result["aggregate"]["dynamic_evidence"]["hit_at_5"] == 1
    assert result["metric_definition"]["all_cases_single_gold"] is False
    comparison = result["ordered_stage_comparisons"][-1]
    assert comparison["hit_change_percentage_points"] == 0
    assert comparison["recall_change_percentage_points"] == -50
    assert comparison["lost_cases"] == ["multi"]
    assert result["failure_cases"][0]["missing_gold_by_variant"]["dynamic_evidence"] == ["1"]


def test_gateway_budget_counts_failed_attempt_and_retains_sanitized_failure(tmp_path):
    class Broken:
        async def generate(self, *args):
            raise ConnectionError("provider-secret-must-not-be-written")

    path = tmp_path / "calls.jsonl"
    gateway = RecordedGateway(Broken(), path)
    gateway.max_calls = 1

    async def run():
        with pytest.raises(ConnectionError):
            await gateway.generate("hyde", "public question", {}, [])
        with pytest.raises(RuntimeError, match="budget"):
            await gateway.generate("hyde", "public question", {}, [])

    asyncio.run(run())
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["status"] == "failed"
    assert "provider-secret" not in path.read_text(encoding="utf-8")
