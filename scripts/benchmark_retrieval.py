"""Frozen, paired Recall@5 experiment using real BGE-M3, Qdrant, HyDE and BGE reranking.

The supplied draft source cards are isolated evaluation fixtures, never published
to the application knowledge database. Scores measure source-card retrieval, not
medical answer correctness. No question or gold label is edited after execution.
"""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from scripts.benchmark_metrics import paired_cluster_interval, retrieval_scores

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "doc/配套数据/扩展数据_v2/knowledge"
VARIANTS = (
    "bm25",
    "bge_m3",
    "rrf_without_hyde",
    "rrf_with_hyde",
    "enhanced_rerank",
    "dynamic_evidence",
)


def gold_ids(case):
    values = case.get("relevant_source_ids") or [case.get("source_card_id")]
    if not values or any(not isinstance(value, str) or not value for value in values) or len(set(values)) != len(values):
        raise ValueError("Gold must contain distinct, nonempty source IDs")
    return values


def cluster_id(case):
    return case.get("group_id") or case.get("source_card_id") or "|".join(sorted(gold_ids(case)))


def validate_splits(cases):
    """Paraphrase/topic groups and labeled source IDs cannot cross dev/test."""
    groups, sources = {}, {}
    for case in cases:
        split = case.get("split")
        if split is None:
            continue  # Backwards-compatible legacy fixture with no held-out claim.
        if split not in {"dev", "test"}:
            raise ValueError("Split must be dev or test")
        group = cluster_id(case)
        if group in groups and groups[group] != split:
            raise ValueError("A related question group crosses dev/test")
        groups[group] = split
        for source in gold_ids(case):
            if source in sources and sources[source] != split:
                raise ValueError("A labeled source crosses dev/test")
            sources[source] = split


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_snapshot(args):
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    documents = corpus["documents"]
    cases = [
        json.loads(line)
        for line in args.cases.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ids = [row["id"] for row in documents]
    if len(ids) <= 5 or len(ids) != len(set(ids)):
        raise ValueError(
            "Recall@5 needs more than five uniquely identified source cards"
        )
    if not cases or len({row["id"] for row in cases}) != len(cases):
        raise ValueError("Expected a nonempty case set with unique IDs")
    if len({row["question"] for row in cases}) != len(cases):
        raise ValueError("Duplicate questions are not silently counted again")
    for row in cases:
        if not set(gold_ids(row)) <= set(ids):
            raise ValueError("A gold source is missing from the corpus")
    validate_splits(cases)
    split = getattr(args, "split", "all")
    if split != "all":
        cases = [case for case in cases if case.get("split") == split]
        if not cases:
            raise ValueError("Requested split has no questions")
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "corpus.json").write_text(
        json.dumps(documents, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (args.output / "cases.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in cases),
        encoding="utf-8",
    )
    manifest = {
        "created_at": datetime.now(UTC).isoformat(),
        "scope": "frozen_engineering_source_card_retrieval_not_independent_medical_benchmark",
        "documents": len(documents),
        "questions": len(cases),
        "source_card_clusters": len({cluster_id(row) for row in cases}),
        "gold": "exact_existing_source_id_not_URL; supports_multiple_gold_sources",
        "evaluation_level": "unique_source_document_not_chunk",
        "chunk_level_gold_available": False,
        "label_origin": corpus.get("label_origin", "legacy_tutorial_author_labels"),
        "independent_human_review": corpus.get("independent_human_review", False),
        "selected_split": split,
        "split_counts": {name: sum(case.get("split") == name for case in cases) for name in ("dev", "test")},
        "source_provenance": [{key: doc[key] for key in ("id", "origin_file", "origin_sha256", "excerpt_selection") if key in doc} for doc in documents],
        "source_corpus_sha256": digest(args.corpus),
        "source_cases_sha256": digest(args.cases),
        "frozen_corpus_sha256": digest(args.output / "corpus.json"),
        "frozen_cases_sha256": digest(args.output / "cases.jsonl"),
        "variants": list(VARIANTS),
        "primary_comparison": ["bm25", "enhanced_rerank"],
        "k": 5,
        "rerank_top5_is_before_dynamic_cutoff": True,
        "no_live_knowledge_publication": True,
        "no_test_question_or_gold_edits": True,
        "source_hashes": {
            str(path.relative_to(ROOT)): digest(path)
            for path in [ROOT / "scripts/benchmark_retrieval.py", ROOT / "scripts/benchmark_metrics.py",
                         ROOT / "diabetes_platform/domain/knowledge/service.py",
                         ROOT / "diabetes_platform/infrastructure/retrieval/bge_m3.py",
                         ROOT / "diabetes_platform/infrastructure/retrieval/managed.py"]
        },
    }
    (args.output / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return documents, cases, manifest


class FrozenRepository:
    def __init__(self, chunks):
        self.chunks = chunks

    def active_chunks(self):
        return self.chunks


class RecordedGateway:
    def __init__(self, gateway, output):
        self.gateway, self.output = gateway, output
        self.max_calls, self.attempts = 60, 0

    async def generate(self, task, question, context, sources):
        if self.attempts >= self.max_calls:
            raise RuntimeError("Frozen model-call budget exhausted")
        self.attempts += 1
        started = time.monotonic()
        record = {"task": task, "question": question, "attempt": self.attempts}
        try:
            content = await self.gateway.generate(task, question, context, sources)
            record.update(status="completed", content=content)
            return content
        except Exception as error:
            record.update(status="failed", error_class=type(error).__name__)
            raise
        finally:
            record["elapsed_seconds"] = time.monotonic() - started
            with self.output.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def summarize(rows):
    result = {}
    for name in VARIANTS:
        scores = [row["variants"][name]["scores"] for row in rows]
        result[name] = {
            "questions": len(rows),
            "recall_at_5": statistics.mean(row["recall_at_5"] for row in scores),
            "hit_at_5": statistics.mean(row["hit_at_5"] for row in scores),
            "mrr_at_5": statistics.mean(row["mrr_at_5"] for row in scores),
            "mean_returned": statistics.mean(row["retrieved"] for row in scores),
        }
    return result


async def run(args):
    if not args.allow_live:
        raise SystemExit(
            "This benchmark uses real model inference and cloud HyDE; pass --allow-live"
        )
    # Avoid oversubscribing this shared CPU host. No global application settings are rewritten.
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    os.environ.setdefault("MKL_NUM_THREADS", "2")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    import torch

    torch.set_num_threads(2)
    from diabetes_platform.core.config import Settings
    from diabetes_platform.domain.health.concepts import understand
    from diabetes_platform.domain.knowledge.chunking import chunk_pages
    from diabetes_platform.domain.knowledge.service import (
        ReviewedKnowledge,
        reciprocal_rank_fusion,
    )
    from diabetes_platform.infrastructure.llm.gateway import LLMGateway
    from diabetes_platform.infrastructure.retrieval.bge_m3 import BgeM3Embedder
    from diabetes_platform.infrastructure.retrieval.managed import (
        BGEReranker,
        VectorIndex,
        lexical_search,
    )

    settings = Settings(mode="live")
    if (
        settings.embedding_backend != "bge_m3"
        or not settings.reranker_model
        or not settings.qdrant_url
    ):
        raise ValueError(
            "The benchmark requires configured real BGE-M3, BGE reranker and Qdrant"
        )
    documents, cases, manifest = prepare_snapshot(args)
    if len(cases) > getattr(args, "max_model_calls", 60):
        raise ValueError("HyDE attempts exceed --max-model-calls")
    # Quality inference is deterministic with respect to warm/cold model ownership;
    # keeping it resident avoids forty repeated weight loads. This is recorded below.
    settings.hyde_enabled = True
    settings.rerank_keep_loaded = True
    settings.bge_m3_keep_loaded = True
    chunks = []
    for document in documents:
        version = str(
            uuid5(
                NAMESPACE_URL,
                "benchmark:" + manifest["frozen_corpus_sha256"] + ":" + document["id"],
            )
        )
        pieces = await chunk_pages(
            [{"page": None, "text": document["text"]}],
            version,
            document["title"],
            document["url"],
        )
        for piece in pieces:
            piece.update(source_card_id=document["id"], evaluation_only=True)
        chunks.extend(pieces)
    (args.output / "chunks.json").write_text(
        json.dumps(chunks, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    allowed = {row["id"]: row for row in chunks}
    by_chunk = {row["id"]: row["source_card_id"] for row in chunks}
    if len(allowed) != len(chunks):
        raise ValueError("Duplicate chunk identity")
    embedder = BgeM3Embedder(settings)
    vectors = VectorIndex(settings, embedder)
    vectors.collection = (
        "benchmark_health_"
        + manifest["frozen_corpus_sha256"][:16]
        + "_"
        + embedder.identity[-12:]
    )
    gateway = RecordedGateway(LLMGateway(settings), args.output / "model-calls.jsonl")
    gateway.max_calls = getattr(args, "max_model_calls", 60)
    reranker = BGEReranker(settings.reranker_model, settings)
    knowledge = ReviewedKnowledge(
        FrozenRepository(chunks), vectors, reranker, gateway, settings, lexical_search
    )
    rows = []
    try:
        started = time.monotonic()
        index = await vectors.index(chunks)
        index_seconds = time.monotonic() - started
        print(
            json.dumps(
                {
                    "corpus_indexed": len(chunks),
                    "real_vector_mode": vectors.mode,
                    "seconds": round(index_seconds, 2),
                }
            ),
            flush=True,
        )
        if index["indexed"] != len(chunks) or vectors.mode != "bge_m3_hybrid":
            raise RuntimeError("Real hybrid indexing was not completed")
        with (args.output / "questions.jsonl").open("w", encoding="utf-8") as output:
            for sequence, case in enumerate(cases, 1):
                question = understand(case["question"])["rewritten_question"]
                started = time.monotonic()
                row = {
                    "id": case["id"],
                    "cluster": cluster_id(case),
                    "split": case.get("split"),
                    "question": case["question"],
                    "retrieval_question": question,
                    "relevant_source_ids": gold_ids(case),
                    "variants": {},
                }
                try:
                    state = await knowledge.graph.ainvoke(
                        {
                            "question": question,
                            "chunks": chunks,
                            "use_web": False,
                            "callback": None,
                            "limit": None,
                        }
                    )
                    rankings = state["rankings"]
                    candidates = {
                        "bm25": rankings[0],
                        "bge_m3": rankings[1],
                        "rrf_without_hyde": reciprocal_rank_fusion(
                            rankings[:2],
                            allowed,
                            k=settings.retrieval_rrf_k,
                            limit=settings.retrieval_candidate_limit,
                        ),
                        "rrf_with_hyde": reciprocal_rank_fusion(
                            rankings,
                            allowed,
                            k=settings.retrieval_rrf_k,
                            limit=settings.retrieval_candidate_limit,
                        ),
                        "enhanced_rerank": state["candidates"],
                        "dynamic_evidence": state["sources"],
                    }
                    row["retrieval"] = state["report"]
                    # Rank complete source cards before applying k, avoiding duplicate
                    # chunks crowding out different documents. Gold identity is exact.
                    for name, ranked in candidates.items():
                        ids = list(
                            dict.fromkeys(by_chunk[item["id"]] for item in ranked)
                        )[:5]
                        row["variants"][name] = {
                            "source_ids": ids,
                            "chunk_ids": [item["id"] for item in ranked[:5]],
                            "scores": retrieval_scores(ids, row["relevant_source_ids"]),
                        }
                    row["real_stages_completed"] = state["report"].get(
                        "rerank"
                    ) == "completed" and {
                        route["name"]
                        for route in state["report"]["routes"]
                        if route["status"] == "completed"
                    } >= {"bm25", "vector", "hyde"}
                except Exception as error:  # noqa: BLE001 - preserve denominator without exposing provider errors
                    row.update(
                        error_class=type(error).__name__, real_stages_completed=False
                    )
                    # Keep the measured independent baseline even if the enhanced path fails.
                    baseline = lexical_search(chunks, question)
                    for name in VARIANTS:
                        ids = (
                            list(
                                dict.fromkeys(by_chunk[item["id"]] for item in baseline)
                            )[:5]
                            if name == "bm25"
                            else []
                        )
                        row["variants"][name] = {
                            "source_ids": ids,
                            "scores": retrieval_scores(ids, row["relevant_source_ids"]),
                        }
                row["elapsed_seconds"] = time.monotonic() - started
                rows.append(row)
                output.write(
                    json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
                )
                output.flush()
                print(
                    json.dumps(
                        {
                            "question": sequence,
                            "of": len(cases),
                            "id": row["id"],
                            "bm25_recall5": row["variants"]["bm25"]["scores"][
                                "recall_at_5"
                            ],
                            "enhanced_recall5": row["variants"]["enhanced_rerank"][
                                "scores"
                            ]["recall_at_5"],
                            "real_stages": row["real_stages_completed"],
                            "seconds": round(row["elapsed_seconds"], 2),
                        }
                    ),
                    flush=True,
                )
        aggregate = summarize(rows)
        difference = (
            aggregate["enhanced_rerank"]["recall_at_5"]
            - aggregate["bm25"]["recall_at_5"]
        )
        paired = {
            "baseline": "bm25",
            "enhanced": "enhanced_rerank",
            "absolute_change": difference,
            "percentage_point_change": difference * 100,
            "improved_questions": [
                row["id"]
                for row in rows
                if row["variants"]["enhanced_rerank"]["scores"]["recall_at_5"]
                > row["variants"]["bm25"]["scores"]["recall_at_5"]
            ],
            "regressed_questions": [
                row["id"]
                for row in rows
                if row["variants"]["enhanced_rerank"]["scores"]["recall_at_5"]
                < row["variants"]["bm25"]["scores"]["recall_at_5"]
            ],
            "confidence_interval_95": paired_cluster_interval(
                rows, "bm25", "enhanced_rerank"
            ),
        }
        report = {
            "status": "passed"
            if all(row["real_stages_completed"] for row in rows)
            else "completed_with_stage_failures",
            "created_at": datetime.now(UTC).isoformat(),
            "scope": manifest["scope"],
            "manifest": manifest,
            "chunks": len(chunks),
            "aggregate": aggregate,
            "paired_comparison": paired,
            "real_inference": {
                "embedding": "local_BGE_M3_dense_sparse",
                "vector_database": "Qdrant",
                "collection": vectors.collection,
                "hyde_model": settings.model,
                "reranker": Path(settings.reranker_model).name,
                "reranker_keep_loaded_for_evaluation": True,
                "index_seconds": index_seconds,
                "indexed": index["indexed"],
                "cloud_hyde_calls": len(
                    (args.output / "model-calls.jsonl")
                    .read_text(encoding="utf-8")
                    .splitlines()
                )
                if (args.output / "model-calls.jsonl").exists()
                else 0,
            },
            "environment": {
                "os": platform.platform(),
                "python": platform.python_version(),
                "torch": torch.__version__,
                "torch_threads": torch.get_num_threads(),
                "device": "cpu",
            },
            "stage_failures": [
                row["id"] for row in rows if not row["real_stages_completed"]
            ],
            "input_hashes_unchanged": digest(args.corpus)
            == manifest["source_corpus_sha256"]
            and digest(args.cases) == manifest["source_cases_sha256"],
            "limits": [
                "Source-grounded author-created engineering questions; independent human/domain review is not implied",
                "Source-document gold measures document retrieval, not exact supporting chunk or medical correctness",
                "Primary Recall@5 is measured before dynamic TopK; final evidence recall is reported separately",
                "A nonpositive measured change is reported unchanged, not replaced by a fabricated uplift",
                "External web search and graph retrieval are disabled to keep the corpus fixed",
            ],
        }
        (args.output / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "evaluation_completed": True,
                    "status": report["status"],
                    "questions": len(rows),
                    "baseline_recall5": aggregate["bm25"]["recall_at_5"],
                    "enhanced_recall5": aggregate["enhanced_rerank"]["recall_at_5"],
                    "delta_pp": paired["percentage_point_change"],
                }
            ),
            flush=True,
        )
        return report
    finally:
        await vectors.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", type=Path, default=DATA / "knowledge_drafts.json")
    parser.add_argument("--cases", type=Path, default=DATA / "retrieval_cases_40.jsonl")
    parser.add_argument("--allow-live", action="store_true")
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument("--max-model-calls", type=int, default=60)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="A new directory; each experiment retains its own evidence",
    )
    arguments = parser.parse_args()
    result = asyncio.run(run(arguments))
    if result["status"] != "passed" or not result["input_hashes_unchanged"]:
        raise SystemExit(1)
