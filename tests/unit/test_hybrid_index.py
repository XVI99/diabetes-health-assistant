"""Controlled model outputs and real local Qdrant; no pretrained weights downloaded."""

import asyncio
import sys
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from qdrant_client import models

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.retrieval.bge_m3 import BgeM3Embedder
from diabetes_platform.infrastructure.retrieval.managed import VectorIndex


def settings(path="", revision=""):
    return SimpleNamespace(bge_m3_model_dir=str(path), bge_m3_device="cpu", bge_m3_revision=revision, qdrant_url="")


def chunk(text, version="version-current", **metadata):
    return {"id": str(uuid4()), "version": version, "title": "合成测试资料", "text": text, **metadata}


def test_bge_adapter_is_lazy_local_and_extracts_both_real_output_fields(tmp_path, monkeypatch):
    calls = []

    class ControlledFlagModel:
        def __init__(self, path, **kwargs):
            calls.append(("load", path, kwargs))

        def encode(self, values, **kwargs):
            calls.append(("encode", values, kwargs))
            return {
                "dense_vecs": np.array([[1.0, 0.5] for _ in values], dtype=np.float32),
                "lexical_weights": [{"9": np.float32(0.75), "12": np.float32(0.25), "99": 0} for _ in values],
            }

    monkeypatch.setitem(sys.modules, "FlagEmbedding", SimpleNamespace(BGEM3FlagModel=ControlledFlagModel))
    embedder = BgeM3Embedder(settings(tmp_path))
    assert embedder.enabled and embedder.hybrid and not calls
    values = asyncio.run(embedder.embed_hybrid(["人工合成甲", "人工合成乙"]))
    assert values == [{"dense": [1.0, 0.5], "sparse": {9: 0.75, 12: 0.25}}] * 2
    assert calls[0] == ("load", str(tmp_path.resolve()), {"use_fp16": False, "devices": "cpu", "trust_remote_code": False, "local_files_only": True})
    assert calls[1][2]["return_dense"] is True
    assert calls[1][2]["return_sparse"] is True
    assert calls[1][2]["return_colbert_vecs"] is False
    assert asyncio.run(embedder.embed(["合成段落"])) == [[1.0, 0.5]]
    assert sum(call[0] == "load" for call in calls) == 1
    assert asyncio.run(embedder.embed_hybrid([])) == []
    assert embedder.identity != BgeM3Embedder(settings(tmp_path, "changed-revision")).identity


def test_bge_disabled_does_not_download_and_missing_directory_is_rejected(tmp_path):
    embedder = BgeM3Embedder(settings())
    assert not embedder.enabled and embedder.model is None
    with pytest.raises(AppError, match="尚未配置"):
        asyncio.run(embedder.embed(["合成问题"]))
    with pytest.raises(ValueError, match="本地模型目录"):
        BgeM3Embedder(settings(tmp_path / "absent"))


@pytest.mark.parametrize("output", [
    {"dense_vecs": [[0, 0]], "lexical_weights": [{"1": 1}]},
    {"dense_vecs": [[float("nan"), 1]], "lexical_weights": [{"1": 1}]},
    {"dense_vecs": [[1, 0]], "lexical_weights": [{}]},
    {"dense_vecs": [[1, 0]], "lexical_weights": [{"1": float("inf")}]},
    {"dense_vecs": [[1, 0]], "lexical_weights": [{"-1": 1}]},
    {"dense_vecs": [[1, 0]], "lexical_weights": [{"1": -1}]},
    {"dense_vecs": [[1, 0]], "lexical_weights": []},
    {"dense_vecs": [], "lexical_weights": []},
    {"dense_vecs": [[1, 0]], "lexical_weights": [{1: 1, "1": 1}]},
])
def test_bge_rejects_invalid_or_incomplete_output(tmp_path, output):
    embedder = BgeM3Embedder(settings(tmp_path))
    embedder.model = SimpleNamespace(encode=lambda values, **kwargs: output)
    with pytest.raises(AppError):
        asyncio.run(embedder.embed_hybrid(["人工合成输入"]))


class ControlledHybrid:
    """Deliberately deterministic vectors test the protocol, not model quality."""

    enabled, hybrid, identity = True, True, "controlled_dense_sparse_protocol"

    async def embed_hybrid(self, texts):
        rows = []
        for text in texts:
            if "synthetic_dense_alpha" in text:
                rows.append({"dense": [1.0, 0.0], "sparse": {1: 1.0}})
            elif "synthetic_sparse_beta" in text:
                rows.append({"dense": [0.0, 1.0], "sparse": {9: 1.0}})
            else:
                rows.append({"dense": [1.0, 0.0], "sparse": {9: 1.0}})
        return rows


def test_real_qdrant_hybrid_routes_version_filter_and_targeted_cleanup():
    async def run():
        index = VectorIndex(settings(), ControlledHybrid())
        alpha, beta = chunk("synthetic_dense_alpha"), chunk("synthetic_sparse_beta")
        retired = chunk("mixed_query", "version-retired")
        try:
            prepared = await index.embed_chunks([alpha, beta, retired])
            assert set(prepared[0]) == {"id", "dense", "sparse"}
            assert not await index.client.collection_exists(index.collection)
            stats = await index.write([alpha, beta, retired], prepared)
            assert stats == {"mode": "bge_m3_hybrid", "expected": 3, "indexed": 3, "lexical_chunks": 3, "model": ControlledHybrid.identity, "dimension": 2}
            config = (await index.client.get_collection(index.collection)).config.params
            assert set(config.vectors) == {"dense"}
            assert set(config.sparse_vectors) == {"sparse"}
            current_filter = models.Filter(must=[models.FieldCondition(key="version", match=models.MatchValue(value="version-current"))])
            dense = await index.client.query_points(index.collection, query=[1.0, 0.0], using="dense", query_filter=current_filter, limit=1)
            sparse = await index.client.query_points(index.collection, query=models.SparseVector(indices=[9], values=[1.0]), using="sparse", query_filter=current_filter, limit=1)
            assert str(dense.points[0].id) == alpha["id"]
            assert str(sparse.points[0].id) == beta["id"]
            result = await index.search("mixed_query", limit=2, allowed_versions={"version-current"})
            assert {row["id"] for row in result} == {alpha["id"], beta["id"]}
            assert "dense" in next(row for row in result if row["id"] == alpha["id"])["routes"]
            assert "sparse" in next(row for row in result if row["id"] == beta["id"])["routes"]
            assert await index.search("mixed_query", allowed_versions=set()) == []
            assert await index.delete_version("version-retired") == 1
            assert (await index.client.count(index.collection, exact=True)).count == 2
            assert {row["id"] for row in await index.search("mixed_query")} == {alpha["id"], beta["id"]}
            assert await index.delete_version("does-not-exist") == 0
        finally:
            await index.close()

    asyncio.run(run())


def test_dense_embedding_enrichment_and_separate_write_are_compatible():
    class RecordingDense:
        enabled, identity = True, "controlled_dense_metadata"

        def __init__(self):
            self.texts = []

        async def embed(self, texts):
            self.texts.extend(texts)
            return [[1.0, 0.0] for _ in texts]

    async def run():
        embedder = RecordingDense()
        index = VectorIndex(settings(), embedder)
        item = chunk("合成证据", section_path=["一级", "二级"], topics=["问卷解释"], canonical_terms=[{"canonical": "体质指数"}])
        try:
            prepared = await index.embed_chunks([item])
            assert "文档：合成测试资料" in embedder.texts[0]
            assert "章节：一级、二级" in embedder.texts[0]
            assert "主题：问卷解释" in embedder.texts[0]
            assert "规范术语：体质指数" in embedder.texts[0]
            assert "证据原文：合成证据" in embedder.texts[0]
            assert set(prepared[0]) == {"id", "dense"}
            assert not index.ready
            assert (await index.write([item], prepared))["indexed"] == 1
            assert (await index.search("合成证据"))[0]["id"] == item["id"]
            assert (await index.index([item]))["mode"] == "dense"
        finally:
            await index.close()

    asyncio.run(run())


def test_unconfigured_lexical_mode_reports_no_fake_vectors():
    async def run():
        index = VectorIndex(settings(), SimpleNamespace(enabled=False, identity="not-configured"))
        try:
            item = chunk("合成词项")
            assert await index.embed_chunks([item]) == []
            assert await index.index([item]) == {"mode": "lexical", "expected": 1, "indexed": 0, "lexical_chunks": 1, "model": "none", "dimension": 0}
            assert not index.ready
            assert await index.search("合成词项") == []
            assert await index.delete_version(item["version"]) == 0
        finally:
            await index.close()

    asyncio.run(run())


def test_write_rejects_missing_wrong_id_and_dimension_before_any_mutation():
    async def run():
        index = VectorIndex(settings(), ControlledHybrid())
        item = chunk("synthetic_dense_alpha")
        try:
            with pytest.raises(AppError, match="数量"):
                await index.write([item], [])
            with pytest.raises(AppError, match="ID"):
                await index.write([item], [{"id": str(uuid4()), "dense": [1.0, 0.0], "sparse": {1: 1.0}}])
            other = chunk("synthetic_sparse_beta")
            with pytest.raises(AppError, match="维度"):
                await index.write([item, other], [
                    {"id": item["id"], "dense": [1.0, 0.0], "sparse": {1: 1.0}},
                    {"id": other["id"], "dense": [1.0, 0.0, 0.0], "sparse": {9: 1.0}},
                ])
            assert not await index.client.collection_exists(index.collection)
        finally:
            await index.close()

    asyncio.run(run())
