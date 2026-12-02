import asyncio
import hashlib
import json
import socket
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import experiment_retrieval_language as experiment
from scripts.experiment_retrieval_language import (
    CONTROL,
    ORIGINAL_ENGLISH_IDS,
    ROOT,
    SOURCE_FILES,
    ForbiddenExternalCall,
    NoCloudGateway,
    deny_network,
    digest,
    fixed_settings,
    prepare_pairs,
    score_ranking,
    validate_recall_handoff,
    worker,
    write_json,
)


def source_snapshot(tmp_path):
    root = Path(__file__).resolve().parents[2]
    source = tmp_path / "source"
    source.mkdir()
    cases = (root / "data/evaluation/depth_retrieval_cases.jsonl").read_bytes()
    documents = json.loads((root / "data/evaluation/depth_retrieval_corpus.json").read_text(encoding="utf-8"))["documents"]
    corpus = json.dumps(documents, ensure_ascii=False).encode("utf-8")
    (source / "cases.jsonl").write_bytes(cases)
    (source / "corpus.json").write_bytes(corpus)
    (source / "manifest.json").write_text(json.dumps({"frozen_cases_sha256": hashlib.sha256(cases).hexdigest(),
                                                     "frozen_corpus_sha256": hashlib.sha256(corpus).hexdigest()}), encoding="utf-8")
    return source


def test_controls_preserve_gold_identity_split_and_original_English(tmp_path):
    pairs, _ = prepare_pairs(source_snapshot(tmp_path), CONTROL)
    assert len(pairs) == 20
    assert sum(row["split"] == "test" for row in pairs) == 15
    assert {row["id"] for row in pairs if row["originally_english"]} == ORIGINAL_ENGLISH_IDS
    assert all(row["original_question"] == row["english_question"] for row in pairs if row["originally_english"])
    assert sum(len(row["relevant_source_ids"]) == 2 for row in pairs) == 5


@pytest.mark.parametrize("change", ["gold", "missing", "duplicate", "original_english", "snapshot"])
def test_control_rejects_changed_labels_or_case_identity(tmp_path, change):
    data = json.loads(CONTROL.read_text(encoding="utf-8"))
    if change == "gold":
        data["cases"][0]["relevant_source_ids"] = ["W15"]
    elif change == "missing":
        data["cases"].pop()
    elif change == "duplicate":
        data["cases"].append(data["cases"][0])
    elif change == "original_english":
        data["cases"][1]["english_question"] += " changed"
    else:
        data["source_cases_sha256"] = "wrong"
    control = tmp_path / "control.json"
    control.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        prepare_pairs(source_snapshot(tmp_path), control)


def test_cloud_or_socket_call_fails_outside_ordinary_exception_fallback():
    gateway = NoCloudGateway()
    with pytest.raises(ForbiddenExternalCall):
        asyncio.run(gateway.generate("hyde", "question", {}, []))
    assert gateway.calls == 1
    with deny_network() as attempts, pytest.raises(ForbiddenExternalCall):
        socket.create_connection(("example.invalid", 443))
    assert attempts == ["connection_blocked"]


def test_fixed_configuration_disables_cloud_and_does_not_load_env():
    settings = fixed_settings(Path("local-bge"), Path("local-reranker"))
    assert settings.hyde_enabled is False and settings.qdrant_url == ""
    assert settings.retrieval_rrf_k == 60 and settings.retrieval_candidate_limit == 8
    assert settings.rerank_max_length == 512 and settings.rerank_batch_size == 4
    assert not hasattr(settings, "api_key")


def test_document_metrics_deduplicate_chunks_without_changing_multi_gold_denominator():
    report = score_ranking([{"id": "a"}, {"id": "b"}, {"id": "c"}], {"a": "one", "b": "one", "c": "other"}, ["one", "two"])
    assert report["source_ids"] == ["one", "other"]
    assert report["scores"]["recall_at_5"] == 0.5
    assert report["scores"]["hit_at_5"] == 1


def recall_snapshot(tmp_path):
    source = source_snapshot(tmp_path)
    output = tmp_path / "staged"
    output.mkdir()
    pairs, _ = prepare_pairs(source, CONTROL)
    chunks = [{"id": name, "version": "frozen", "source_card_id": source_id, "text": name, "title": name}
              for name, source_id in (("a", "W01"), ("b", "W02"))]
    write_json(output / "pairs.json", pairs)
    write_json(output / "chunks.json", chunks)
    manifest = {"source_run": str(source), "source_inputs": {name: digest(source / name) for name in ("cases.jsonl", "corpus.json", "manifest.json")},
                "source_sha256": {name: digest(ROOT / name) for name in SOURCE_FILES}, "control_path": str(CONTROL), "control_sha256": digest(CONTROL),
                "frozen_pairs_sha256": digest(output / "pairs.json"), "frozen_chunks_sha256": digest(output / "chunks.json"),
                "configuration": vars(fixed_settings(Path("local-bge"), Path("local-reranker"))), "models": {"embedding": {}, "reranker": {}}}
    write_json(output / "manifest.json", manifest)
    rankings = [[{"id": "a", "score": 1.0}, {"id": "b", "score": 0.5}], [{"id": "b", "score": 1.0}, {"id": "a", "score": 0.5}]]
    candidates = [dict(chunk, rrf_score=1 / 61 + 1 / 62) for chunk in chunks]
    by_chunk = {chunk["id"]: chunk["source_card_id"] for chunk in chunks}
    rows = []
    for index, pair in enumerate(pairs):
        row = {key: pair[key] for key in ("id", "split", "group_id", "relevant_source_ids", "originally_english")}
        row.update(arm_order=["original", "english"] if index % 2 == 0 else ["english", "original"], arms={})
        for arm in ("original", "english"):
            row["arms"][arm] = {"state": {"question": pair[arm + "_question"], "rankings": deepcopy(rankings), "candidates": deepcopy(candidates),
                                           "report": {"routes": [{"name": name, "status": status} for name, status in (("bm25", "completed"), ("vector", "completed"), ("hyde", "disabled"))], "warnings": []}},
                                 "variants": {name: {**score_ranking(ranking, by_chunk, pair["relevant_source_ids"]), "latency_ms": 1.0}
                                              for name, ranking in zip(("bm25", "bge_m3", "rrf"), [*rankings, candidates])}}
        rows.append(row)
    persist_recall(output, rows)
    return output, rows


def persist_recall(output, rows):
    (output / "recall-candidates.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    write_json(output / "recall-report.json", {"status": "passed", "output_sha256": digest(output / "recall-candidates.jsonl"),
                                              "manifest_sha256": digest(output / "manifest.json"), "source_sha256": manifest["source_sha256"],
                                              "model_unchanged": True, "model_service_calls": 0, "network_attempts": 0})


def test_stage_handoff_preserves_full_candidates_and_all_forty_arms(tmp_path):
    output, _ = recall_snapshot(tmp_path)
    rows = validate_recall_handoff(output)
    assert len(rows) == 20 and all(len(row["arms"]) == 2 for row in rows)
    assert rows[0]["arms"]["original"]["state"]["candidates"][0]["text"] == "a"


@pytest.mark.parametrize("change", ["missing_pair", "missing_arm", "gold", "order", "candidate_order", "candidate_text", "question", "route", "metric"])
def test_stage_handoff_rejects_semantic_changes_even_with_recomputed_file_hash(tmp_path, change):
    output, rows = recall_snapshot(tmp_path)
    state = rows[0]["arms"]["original"]["state"]
    if change == "missing_pair":
        rows.pop()
    elif change == "missing_arm":
        del rows[0]["arms"]["english"]
    elif change == "gold":
        rows[0]["relevant_source_ids"] = ["W15"]
    elif change == "order":
        rows[0]["arm_order"].reverse()
    elif change == "candidate_order":
        state["candidates"].reverse()
    elif change == "candidate_text":
        state["candidates"][0]["text"] = "changed"
    elif change == "question":
        state["question"] = "new question"
    elif change == "route":
        state["report"]["routes"][0]["status"] = "failed"
    else:
        rows[0]["arms"]["original"]["variants"]["bm25"]["scores"]["recall_at_5"] = -1
    persist_recall(output, rows)
    with pytest.raises(ValueError):
        validate_recall_handoff(output)


def test_failed_recall_child_never_starts_rerank_child(tmp_path):
    output, _ = recall_snapshot(tmp_path)
    calls = []

    def failed_runner(command, **kwargs):
        calls.append(command)
        write_json(output / "recall-report.json", {"status": "failed"})
        return SimpleNamespace(returncode=1)

    phases = experiment.run_phases(output, runner=failed_runner)
    assert len(calls) == len(phases) == 1
    assert "recall" in calls[0] and "rerank" not in calls[0]


@pytest.mark.parametrize("phase", ["recall", "rerank"])
def test_worker_loads_only_its_own_model_and_never_calls_cloud(tmp_path, monkeypatch, phase):
    from diabetes_platform.infrastructure.retrieval import bge_m3, managed

    output, _ = recall_snapshot(tmp_path)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(set_num_threads=lambda value: None, set_num_interop_threads=lambda value: None,
                                                            get_num_threads=lambda: 2, get_num_interop_threads=lambda: 1, __version__="controlled_test"))
    monkeypatch.setattr(experiment, "model_fingerprint", lambda path: {})
    loaded = []

    class FakeEmbedder:
        def __init__(self, settings):
            if phase != "recall":
                raise AssertionError("Rerank stage must not instantiate BGE")
            loaded.append("embedding")

    class FakeVectors:
        mode = "bge_m3_hybrid"

        def __init__(self, settings, embedder):
            if phase != "recall":
                raise AssertionError("Rerank stage must not instantiate Qdrant")

        async def index(self, chunks):
            return {"indexed": len(chunks)}

        async def search(self, question, **kwargs):
            return [{"id": "a", "score": 1.0}, {"id": "b", "score": 0.5}]

        async def close(self):
            pass

    class FakeReranker:
        def __init__(self, model, settings):
            if phase != "rerank":
                raise AssertionError("Recall stage must not instantiate reranker")
            loaded.append("reranker")

        async def rank(self, question, candidates):
            return [dict(item, rerank_score=0.8) for item in candidates]

    monkeypatch.setattr(bge_m3, "BgeM3Embedder", FakeEmbedder)
    monkeypatch.setattr(managed, "VectorIndex", FakeVectors)
    monkeypatch.setattr(managed, "BGEReranker", FakeReranker)
    monkeypatch.setattr(managed, "lexical_search", lambda chunks, question: [{"id": "a", "score": 1.0}, {"id": "b", "score": 0.5}])
    if phase == "recall":
        (output / "recall-candidates.jsonl").unlink()
        (output / "recall-report.json").unlink()
    report = asyncio.run(worker(output, phase))
    assert report["status"] == "passed" and report["completed_pairs"] == 20
    assert report["model_service_calls"] == report["network_attempts"] == 0
    assert loaded == ["embedding" if phase == "recall" else "reranker"]
