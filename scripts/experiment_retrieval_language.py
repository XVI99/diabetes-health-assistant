"""Paired original/English retrieval with frozen gold and strictly local models.

Does not modify the historical benchmark, labels, source corpus or live index.
English wording is frozen before inference; all network connections are denied.
"""

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.benchmark_metrics import latency_summary, retrieval_scores

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUN = ROOT / "artifacts/depth-upgrade/retrieval/live-20261115"
CONTROL = ROOT / "data/evaluation/depth_retrieval_english_control.json"
VARIANTS = ("bm25", "bge_m3", "rrf", "rerank", "dynamic_evidence")
ORIGINAL_ENGLISH_IDS = {"depth-002", "depth-010", "depth-014"}
SOURCE_FILES = (
    "scripts/experiment_retrieval_language.py",
    "scripts/benchmark_metrics.py",
    "diabetes_platform/domain/knowledge/service.py",
    "diabetes_platform/infrastructure/retrieval/managed.py",
    "diabetes_platform/infrastructure/retrieval/bge_m3.py",
)


def digest(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


class ForbiddenExternalCall(BaseException):
    """Fail hard even if production route isolation catches ordinary exceptions."""


class NoCloudGateway:
    def __init__(self):
        self.calls = 0

    async def generate(self, *args, **kwargs):
        self.calls += 1
        raise ForbiddenExternalCall("This language-control experiment forbids model-service calls")


@contextmanager
def deny_network():
    attempts = []

    def denied(*args, **kwargs):
        attempts.append("connection_blocked")
        raise ForbiddenExternalCall("All network connections are forbidden in this experiment")

    with patch("socket.socket.connect", denied), patch("socket.socket.connect_ex", denied), patch("socket.create_connection", denied):
        yield attempts


def prepare_pairs(source_run, control_path):
    manifest = json.loads((source_run / "manifest.json").read_text(encoding="utf-8"))
    if digest(source_run / "cases.jsonl") != manifest["frozen_cases_sha256"]:
        raise ValueError("Historical frozen cases changed")
    if digest(source_run / "corpus.json") != manifest["frozen_corpus_sha256"]:
        raise ValueError("Historical frozen corpus changed")
    cases = [json.loads(line) for line in (source_run / "cases.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    control = json.loads(control_path.read_text(encoding="utf-8"))
    if control["source_cases_sha256"] != digest(source_run / "cases.jsonl"):
        raise ValueError("English control is bound to a different case snapshot")
    translations = control["cases"]
    by_id = {row["id"]: row for row in translations}
    if len(by_id) != len(translations) or set(by_id) != {row["id"] for row in cases}:
        raise ValueError("English controls must match all original identities exactly once")
    if len({row["english_question"] for row in translations}) != len(translations):
        raise ValueError("English controls cannot duplicate questions")
    pairs = []
    for case in cases:
        translated = by_id[case["id"]]
        if translated["relevant_source_ids"] != case["relevant_source_ids"]:
            raise ValueError("English control must not change original gold")
        if not translated.get("meaning_check") or not translated.get("english_question", "").strip():
            raise ValueError("English wording and meaning check are required")
        if case["id"] in ORIGINAL_ENGLISH_IDS and translated["english_question"] != case["question"]:
            raise ValueError("Originally English questions must remain verbatim")
        pairs.append({**case, "original_question": case["question"], "english_question": translated["english_question"],
                      "originally_english": case["id"] in ORIGINAL_ENGLISH_IDS, "meaning_check": translated["meaning_check"]})
    return pairs, control


def fixed_settings(embedding_path, reranker_path):
    # These equal the prior run's fixed production defaults/explicit candidate limit.
    # No .env, model key, remote URL or developer database is loaded.
    return SimpleNamespace(
        mode="live", hyde_enabled=False, qdrant_url="", embedding_batch_size=32,
        bge_m3_model_dir=str(embedding_path), bge_m3_device="cpu", bge_m3_revision="", bge_m3_keep_loaded=True,
        reranker_model=str(reranker_path), rerank_keep_loaded=True, rerank_batch_size=4, rerank_max_length=512,
        retrieval_rrf_k=60, retrieval_candidate_limit=8, route_timeout_seconds=60, rerank_timeout_seconds=60,
        rerank_min_top_k=1, rerank_max_top_k=4, rerank_gap_abs=0.25, rerank_gap_ratio=0.5, rerank_min_score=0.05,
    )


def model_fingerprint(path):
    if not path.is_dir():
        raise ValueError("Model must be an existing local directory")
    return {item.relative_to(path).as_posix(): {"bytes": item.stat().st_size, "sha256": digest(item)}
            for item in sorted(path.rglob("*")) if item.is_file()}


def score_ranking(ranking, by_chunk, gold):
    source_ids = list(dict.fromkeys(by_chunk[item["id"]] for item in ranking))[:5]
    all_sources = list(dict.fromkeys(by_chunk[item["id"]] for item in ranking))
    return {
        "source_ids": source_ids, "chunk_ids": [item["id"] for item in ranking],
        "scores": retrieval_scores(source_ids, gold),
        "gold_document_ranks": {key: all_sources.index(key) + 1 if key in all_sources else None for key in gold},
        "candidate_ranking": [
            {"chunk_id": item["id"], "source_id": by_chunk[item["id"]], "chunk_rank": rank,
             "source_rank": all_sources.index(by_chunk[item["id"]]) + 1,
             **{key: item[key] for key in ("score", "rrf_score", "rerank_score", "routes", "route_scores") if key in item}}
            for rank, item in enumerate(ranking, 1)
        ],
    }


def aggregate(rows, arm, split=None, translated_only=False):
    selected = [row for row in rows if (split is None or row["split"] == split) and (not translated_only or not row["originally_english"])]
    result = {}
    for variant in VARIANTS:
        values = [row["arms"][arm]["variants"][variant] for row in selected]
        result[variant] = {"questions": len(values),
                           **{key: statistics.mean(item["scores"][key] for item in values) for key in ("recall_at_5", "hit_at_5", "mrr_at_5")},
                           "latency": latency_summary([item["latency_ms"] for item in values])}
    return result


async def recall_question(knowledge, question, chunks, by_chunk, gold):
    state = {"question": question, "chunks": chunks, "use_web": False, "callback": None, "limit": None}
    started = time.perf_counter()
    state.update(await knowledge.recall(state))
    recall_ms = (time.perf_counter() - started) * 1000
    routes = {route["name"]: route for route in state["report"]["routes"]}
    if set(routes) != {"bm25", "vector", "hyde"} or routes["hyde"]["status"] != "disabled" or any(routes[name]["status"] != "completed" for name in ("bm25", "vector")):
        raise ValueError("Only completed local BM25/vector routes with disabled HyDE are acceptable")
    rankings = dict(zip(("bm25", "bge_m3"), state["rankings"]))
    times = {"bm25": routes["bm25"]["elapsed_ms"], "bge_m3": routes["vector"]["elapsed_ms"]}
    started = time.perf_counter()
    state.update(await knowledge.fuse(state))
    times["rrf"] = recall_ms + (time.perf_counter() - started) * 1000
    rankings["rrf"] = state["candidates"]
    return {"variants": {name: {**score_ranking(ranked, by_chunk, gold), "latency_ms": times[name]} for name, ranked in rankings.items()},
            "state": {key: state[key] for key in ("question", "rankings", "candidates", "report")}, "parallel_recall_wall_ms": recall_ms}


async def rerank_question(knowledge, recalled, by_chunk, gold):
    state = recalled["state"]
    state.update(callback=None, limit=None)
    variants = dict(recalled["variants"])
    started = time.perf_counter()
    state.update(await knowledge.rerank(state))
    rerank_ms = (time.perf_counter() - started) * 1000
    if state["report"]["rerank"] != "completed":
        raise ValueError("Real local reranking must complete; fallback is not a measured success")
    variants["rerank"] = {**score_ranking(state["candidates"], by_chunk, gold), "latency_ms": variants["rrf"]["latency_ms"] + rerank_ms}
    started = time.perf_counter()
    state.update(await knowledge.select(state))
    select_ms = (time.perf_counter() - started) * 1000
    variants["dynamic_evidence"] = {**score_ranking(state["sources"], by_chunk, gold), "latency_ms": variants["rerank"]["latency_ms"] + select_ms}
    return {"variants": variants, "routes": state["report"]["routes"], "rerank": state["report"]["rerank"],
            "stage_compute_ms": {"parallel_recall_fusion": recalled["variants"]["rrf"]["latency_ms"], "rerank": rerank_ms, "select": select_ms}}


def configure_worker_runtime():
    for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY"):
        os.environ[name] = "1"
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = "2"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"


def validate_snapshot(output):
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if any(digest(ROOT / name) != value for name, value in manifest["source_sha256"].items()):
        raise ValueError("Experiment source changed between stages")
    if any(digest(Path(manifest["source_run"]) / name) != value for name, value in manifest["source_inputs"].items()):
        raise ValueError("Original frozen benchmark changed between stages")
    if digest(Path(manifest["control_path"])) != manifest["control_sha256"]:
        raise ValueError("English control changed between stages")
    for filename, key in (("pairs.json", "frozen_pairs_sha256"), ("chunks.json", "frozen_chunks_sha256")):
        if digest(output / filename) != manifest[key]:
            raise ValueError("Frozen experiment input changed between stages")
    return manifest


def validate_recall_handoff(output):
    """Validate frozen IDs, all forty arms, candidate content and exact RRF order."""
    manifest = validate_snapshot(output)
    report = json.loads((output / "recall-report.json").read_text(encoding="utf-8"))
    if report["status"] != "passed" or digest(output / "recall-candidates.jsonl") != report["output_sha256"]:
        raise ValueError("Recall stage failed or its candidate file changed")
    if (report["manifest_sha256"] != digest(output / "manifest.json") or report["source_sha256"] != manifest["source_sha256"]
            or report["model_unchanged"] is not True or report["model_service_calls"] != 0 or report["network_attempts"] != 0):
        raise ValueError("Recall stage has invalid provenance or isolation")
    pairs = json.loads((output / "pairs.json").read_text(encoding="utf-8"))
    chunks = {item["id"]: item for item in json.loads((output / "chunks.json").read_text(encoding="utf-8"))}
    rows = [json.loads(line) for line in (output / "recall-candidates.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(rows) != len(pairs):
        raise ValueError("Every original pair must complete before reranking")
    for position, (pair, row) in enumerate(zip(pairs, rows)):
        order = ["original", "english"] if position % 2 == 0 else ["english", "original"]
        if (any(row[key] != pair[key] for key in ("id", "split", "group_id", "relevant_source_ids", "originally_english"))
                or set(row["arms"]) != {"original", "english"} or row["arm_order"] != order):
            raise ValueError("Pair identity, gold or language arms changed")
        for arm, recalled in row["arms"].items():
            state = recalled["state"]
            if state["question"] != pair[arm + "_question"] or len(state["rankings"]) != 2:
                raise ValueError("Question or recall routes changed")
            routes = {route["name"]: route["status"] for route in state["report"]["routes"]}
            if routes != {"bm25": "completed", "vector": "completed", "hyde": "disabled"}:
                raise ValueError("Only completed local recall may cross stages")
            scores = {}
            for ranking in state["rankings"]:
                seen = set()
                for rank, item in enumerate(ranking, 1):
                    if item["id"] not in chunks or not math.isfinite(item["score"]):
                        raise ValueError("Invalid raw ranking")
                    if item["id"] not in seen:
                        scores[item["id"]] = scores.get(item["id"], 0) + 1 / (manifest["configuration"]["retrieval_rrf_k"] + rank)
                        seen.add(item["id"])
            ordered = sorted(scores, key=lambda key: (-scores[key], key))[:manifest["configuration"]["retrieval_candidate_limit"]]
            expected = [dict(chunks[key], rrf_score=scores[key]) for key in ordered]
            if state["candidates"] != expected:
                raise ValueError("Frozen candidate content or RRF order changed")
            by_chunk = {key: chunk["source_card_id"] for key, chunk in chunks.items()}
            for name, ranking in zip(("bm25", "bge_m3", "rrf"), [*state["rankings"], expected]):
                measured = recalled["variants"][name]
                expected_score = score_ranking(ranking, by_chunk, pair["relevant_source_ids"])
                if any(measured[key] != value for key, value in expected_score.items()) or not math.isfinite(measured["latency_ms"]) or measured["latency_ms"] < 0:
                    raise ValueError("Recall metrics or timing changed")
    return rows


async def worker(output, phase):
    configure_worker_runtime()
    import torch

    from diabetes_platform.domain.knowledge.service import ReviewedKnowledge
    from diabetes_platform.infrastructure.retrieval.bge_m3 import BgeM3Embedder
    from diabetes_platform.infrastructure.retrieval.managed import (
        BGEReranker,
        VectorIndex,
        lexical_search,
    )

    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    manifest = validate_snapshot(output)
    pairs = json.loads((output / "pairs.json").read_text(encoding="utf-8"))
    chunks = json.loads((output / "chunks.json").read_text(encoding="utf-8"))
    by_chunk = {item["id"]: item["source_card_id"] for item in chunks}
    settings = SimpleNamespace(**manifest["configuration"])
    model_key, model_path = ("embedding", settings.bge_m3_model_dir) if phase == "recall" else ("reranker", settings.reranker_model)
    if model_fingerprint(Path(model_path)) != manifest["models"][model_key]:
        raise ValueError("Local model changed before stage inference")
    gateway = NoCloudGateway()
    rows = []
    handoff_hashes = {}
    started_stage = time.perf_counter()
    index_seconds = None
    with deny_network() as network_attempts:
        # The phase owns exactly one model. The coordinator never imports torch.
        vectors = VectorIndex(settings, BgeM3Embedder(settings)) if phase == "recall" else None
        reranker = BGEReranker(settings.reranker_model, settings) if phase == "rerank" else None
        knowledge = ReviewedKnowledge(None, vectors, reranker, gateway, settings, lexical_search)
        try:
            if phase == "recall":
                started = time.perf_counter()
                indexed = await vectors.index(chunks)
                index_seconds = time.perf_counter() - started
                if indexed["indexed"] != len(chunks) or vectors.mode != "bge_m3_hybrid":
                    raise ValueError("All original chunks require actual dense/sparse indexing")
                lexical_search(chunks, "diabetes")  # Fixed, non-evaluated tokenizer warm-up.
                recalled_rows = None
            else:
                recalled_rows = validate_recall_handoff(output)
                handoff_hashes = {name: digest(output / name) for name in ("recall-report.json", "recall-candidates.jsonl")}
                await reranker.rank("diabetes", chunks[:2])
            target = output / ("recall-candidates.jsonl" if phase == "recall" else "questions.jsonl")
            with target.open("x", encoding="utf-8") as stream:
                for position, pair in enumerate(pairs):
                    order = ("original", "english") if position % 2 == 0 else ("english", "original")
                    row = {key: pair[key] for key in ("id", "split", "group_id", "relevant_source_ids", "originally_english")}
                    row.update(arm_order=list(order), arms={})
                    for arm in order:
                        row["arms"][arm] = (await recall_question(knowledge, pair[arm + "_question"], chunks, by_chunk, pair["relevant_source_ids"]) if phase == "recall"
                                            else await rerank_question(knowledge, recalled_rows[position]["arms"][arm], by_chunk, pair["relevant_source_ids"]))
                    rows.append(row)
                    stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                    stream.flush()
                    print(json.dumps({"phase": phase, "completed_pairs": len(rows), "of": len(pairs), "id": row["id"]}), flush=True)
        finally:
            if vectors is not None:
                await vectors.close()
    model_unchanged = model_fingerprint(Path(model_path)) == manifest["models"][model_key]
    validate_snapshot(output)
    if any(digest(output / name) != value for name, value in handoff_hashes.items()):
        raise ValueError("Recall handoff changed during reranking")
    report = {"status": "passed" if model_unchanged and gateway.calls == 0 and not network_attempts else "failed", "phase": phase,
              "completed_pairs": len(rows), "output_sha256": digest(target), "model_unchanged": model_unchanged,
              "model_fingerprint_sha256": hashlib.sha256(json.dumps(manifest["models"][model_key], sort_keys=True).encode()).hexdigest(),
              "source_sha256": manifest["source_sha256"], "manifest_sha256": digest(output / "manifest.json"),
              "input_handoff_sha256": handoff_hashes,
              "model_service_calls": gateway.calls, "network_attempts": len(network_attempts), "index_seconds": index_seconds,
              "stage_wall_seconds": time.perf_counter() - started_stage, "pid": os.getpid(),
              "environment": {"os": platform.platform(), "python": platform.python_version(), "torch": torch.__version__, "intraop_threads": torch.get_num_threads(), "interop_threads": torch.get_num_interop_threads(), "device": "cpu",
                              "runtime_env": {name: os.environ[name] for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "TOKENIZERS_PARALLELISM")}}}
    write_json(output / (phase + "-report.json"), report)
    return report


def run_phases(output, runner=subprocess.run):
    """Standard-library parent waits for full process exit before the next phase."""
    processes = []
    for phase in ("recall", "rerank"):
        validate_snapshot(output)
        if phase == "rerank":
            validate_recall_handoff(output)
        started = time.perf_counter()
        with (output / (phase + ".log")).open("x", encoding="utf-8") as stream:
            result = runner([sys.executable, "-m", "scripts.experiment_retrieval_language", "--phase", phase, "--output", str(output)],
                            cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT, check=False)
        item = {"phase": phase, "returncode": result.returncode, "process_wall_seconds": time.perf_counter() - started,
                "log_sha256": digest(output / (phase + ".log")), "process_exited_before_next_phase": True}
        report_path = output / (phase + "-report.json")
        if report_path.exists():
            item["report_sha256"] = digest(report_path)
            item["report"] = json.loads(report_path.read_text(encoding="utf-8"))
        else:
            item["report"] = {"status": "failed", "phase": phase, "reason": "child_exited_without_complete_report", "metrics": None}
            write_json(report_path, item["report"])
        processes.append(item)
        if result.returncode != 0 or item["report"]["status"] != "passed":
            break
    return processes


def run(args):
    # Pure-standard-library coordinator: model imports occur only in child phases.
    if "torch" in sys.modules:
        raise ValueError("Coordinator must start without importing torch")
    pairs, control = prepare_pairs(args.source_run, args.control)
    args.output.mkdir(parents=True, exist_ok=False)
    chunks = json.loads((args.source_run / "chunks.json").read_text(encoding="utf-8"))
    if len({item["id"] for item in chunks}) != len(chunks) or not chunks:
        raise ValueError("Frozen chunk identities are inconsistent")
    settings = fixed_settings(args.embedding_model.resolve(), args.reranker_model.resolve())
    manifest = {"created_at": datetime.now(UTC).isoformat(), "scope": "paired_original_English_two_sequential_local_model_processes",
                "source_run": str(args.source_run.resolve()), "source_inputs": {name: digest(args.source_run / name) for name in ("corpus.json", "cases.jsonl", "chunks.json", "manifest.json")},
                "control_path": str(args.control.resolve()), "control_sha256": digest(args.control), "source_sha256": {name: digest(ROOT / name) for name in SOURCE_FILES},
                "configuration": vars(settings), "models": {"embedding": model_fingerprint(args.embedding_model), "reranker": model_fingerprint(args.reranker_model)},
                "gold_level": "source_document_not_exact_chunk", "k": 5, "parameters_tuned": False,
                "arm_order": "alternate_original_first_and_English_first_by_frozen_case_position",
                "translation": {key: value for key, value in control.items() if key != "cases"},
                "runtime_architecture": "stdlib_parent_then_recall_child_exit_then_rerank_child; never_resident_together",
                "latency_definition": "BM25/vector route_ms include parallel execution; RRF is recall+fusion; rerank/dynamic latency_ms SUM separated phase compute, excluding IPC/model load; NOT end_to_end_latency",
                "network_allowed": False, "hyde_allowed": False, "web_allowed": False}
    write_json(args.output / "pairs.json", pairs)
    write_json(args.output / "chunks.json", chunks)
    manifest.update(frozen_pairs_sha256=digest(args.output / "pairs.json"), frozen_chunks_sha256=digest(args.output / "chunks.json"))
    write_json(args.output / "manifest.json", manifest)
    processes = run_phases(args.output)
    if len(processes) != 2 or any(item["report"]["status"] != "passed" or item["returncode"] != 0 for item in processes):
        report = {"status": "failed", "scope": manifest["scope"], "completed_pairs": 0, "metrics": None, "phases": processes,
                  "limits": ["Incomplete stage execution has no valid paired five-route metric; old results are never substituted"]}
        write_json(args.output / "report.json", report)
        return report
    rows = [json.loads(line) for line in (args.output / "questions.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    if digest(args.output / "questions.jsonl") != processes[1]["report"]["output_sha256"] or len(rows) != len(pairs):
        raise ValueError("Rerank output changed or omitted pairs")
    same_english = all(row["arms"]["original"]["variants"][name]["source_ids"] == row["arms"]["english"]["variants"][name]["source_ids"]
                       for row in rows if row["originally_english"] for name in VARIANTS)
    validate_snapshot(args.output)
    results = {arm: {"all": aggregate(rows, arm), "test": aggregate(rows, arm, split="test"), "translated_only": aggregate(rows, arm, translated_only=True)} for arm in ("original", "english")}
    report = {"status": "passed" if same_english else "failed",
              "created_at": datetime.now(UTC).isoformat(), "scope": manifest["scope"], "pairs": len(rows), "chunks": len(chunks),
              "results": results, "paired_language_change": {name: {key: results["english"]["all"][name][key] - results["original"]["all"][name][key] for key in ("recall_at_5", "hit_at_5", "mrr_at_5")} for name in VARIANTS},
              "checks": {"source_and_fixtures_unchanged": True, "original_English_rankings_identical": same_english, "no_model_service_calls": all(item["report"]["model_service_calls"] == 0 for item in processes), "no_network_attempts": all(item["report"]["network_attempts"] == 0 for item in processes)},
              "phases": processes, "parent_loaded_torch": "torch" in sys.modules, "latency_definition": manifest["latency_definition"],
              "limits": ["Author-prepared English paraphrases lack independent translation/domain review",
                         "Same gold is retained; translation can still subtly change lexical overlap or meaning",
                         "20 author-created cases and 15 English source excerpts are not a representative benchmark",
                         "Measures source-document retrieval, not exact evidence support or medical answer correctness",
                         "In-memory Qdrant isolates language effects but is not a remote Qdrant/network capacity benchmark",
                         "Two separate child processes avoid simultaneous BGE/reranker residency; runtime architecture differs from the earlier failed experiment",
                         "Rerank/dynamic latency is a cross-stage compute sum, not end-to-end latency; host load affects descriptive timing",
                         "Historical HyDE results are a separate run and cannot be merged into these no-HyDE arms"]}
    write_json(args.output / "report.json", report)
    print(json.dumps({"status": report["status"], "pairs": len(rows), "checks": report["checks"]}), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run", type=Path, default=DEFAULT_RUN)
    parser.add_argument("--control", type=Path, default=CONTROL)
    parser.add_argument("--embedding-model", type=Path, default=ROOT / "artifacts/models/bge-m3")
    parser.add_argument("--reranker-model", type=Path, default=ROOT / "artifacts/models/bge-reranker-base")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--phase", choices=("recall", "rerank"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    report = asyncio.run(worker(args.output, args.phase)) if args.phase else run(args)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
