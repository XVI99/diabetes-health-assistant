"""Optional local BGE-M3 dense/sparse inference; no model downloads or hashes-as-vectors.

The normal installation does not import FlagEmbedding or torch. A configured
local model is loaded on the first real encoding request in a worker thread.
"""

import asyncio
import hashlib
import math
import threading
from collections.abc import Mapping
from numbers import Integral
from pathlib import Path

from diabetes_platform.core.errors import AppError


def validate_dense(vector):
    try:
        if not len(vector) or any(isinstance(value, bool) for value in vector):
            raise ValueError
        values = [float(value) for value in vector]
    except (TypeError, ValueError, OverflowError) as exc:
        raise AppError("Embedding返回非法稠密向量", 502) from exc
    if not all(math.isfinite(value) for value in values) or not any(values):
        raise AppError("Embedding返回非有限数值或全零稠密向量", 502)
    return values


def validate_sparse(weights):
    if not isinstance(weights, Mapping):
        raise AppError("BGE-M3返回的稀疏向量不是词项权重映射", 502)
    result = {}
    try:
        for key, value in weights.items():
            if isinstance(key, bool) or isinstance(value, bool):
                raise ValueError
            if not isinstance(key, (str, Integral)) or isinstance(key, str) and not key.isdecimal():
                raise ValueError
            token = int(key)
            weight = float(value)
            if not 0 <= token < 2**32 or not math.isfinite(weight) or weight < 0 or token in result:
                raise ValueError
            if weight:
                result[token] = weight
    except (TypeError, ValueError, OverflowError) as exc:
        raise AppError("BGE-M3返回非法稀疏词项或权重", 502) from exc
    if not result:
        raise AppError("BGE-M3返回空白或全零稀疏向量", 502)
    return result


class BgeM3Embedder:
    hybrid = True

    def __init__(self, settings):
        configured = str(getattr(settings, "bge_m3_model_dir", "") or "").strip()
        self.enabled = bool(configured)
        self.path = Path(configured).expanduser().resolve() if configured else None
        if self.enabled and not self.path.is_dir():
            raise ValueError("BGE_M3_MODEL_DIR必须是已存在的本地模型目录，不自动下载模型")
        self.device = str(getattr(settings, "bge_m3_device", "cpu") or "cpu")
        self.revision = str(getattr(settings, "bge_m3_revision", "") or "")
        self.keep_loaded = bool(getattr(settings, "bge_m3_keep_loaded", True))
        # Identity partitions incompatible indices. Metadata/stat changes and an
        # explicit operator revision invalidate it without hashing multi-GB weights.
        signature = ["bge-m3-dense-sparse-v1", str(self.path or "disabled"), self.revision]
        if self.path:
            for item in sorted(self.path.iterdir()):
                if item.is_file() and item.suffix.lower() in {".json", ".pt", ".bin", ".safetensors"}:
                    info = item.stat()
                    signature.append(f"{item.name}:{info.st_size}:{info.st_mtime_ns}")
                    if item.suffix.lower() == ".json" and info.st_size <= 1024 * 1024:
                        signature.append(hashlib.sha256(item.read_bytes()).hexdigest())
        self.identity = "bge_m3_" + hashlib.sha256("|".join(signature).encode()).hexdigest()[:20]
        self.model = None
        self._lock = threading.Lock()
        self._dimension = None

    def _encode(self, texts):
        with self._lock:
            if self.model is None:
                try:
                    from FlagEmbedding import BGEM3FlagModel
                except ImportError as exc:
                    raise AppError("请先安装requirements-embedding-local.txt中的本地Embedding依赖", 503) from exc
                try:
                    self.model = BGEM3FlagModel(
                        str(self.path), use_fp16=False, devices=self.device,
                        trust_remote_code=False, local_files_only=True,
                    )
                except Exception as exc:
                    raise AppError("本地BGE-M3模型加载失败，请检查模型目录和推理设备", 503) from exc
            try:
                output = self.model.encode(
                    texts, batch_size=8, max_length=8192,
                    return_dense=True, return_sparse=True, return_colbert_vecs=False,
                )
            except Exception as exc:
                raise AppError("本地BGE-M3编码失败，请检查模型文件与推理资源", 503) from exc
            if not isinstance(output, Mapping):
                raise AppError("BGE-M3返回格式错误", 502)
            dense, sparse = output.get("dense_vecs"), output.get("lexical_weights")
            try:
                lengths_match = len(dense) == len(sparse) == len(texts)
            except TypeError:
                lengths_match = False
            if not lengths_match:
                raise AppError("BGE-M3返回的稠密/稀疏向量数量与输入不一致", 502)
            rows = []
            for dense_row, sparse_row in zip(dense, sparse):
                vector = validate_dense(dense_row)
                if self._dimension is not None and len(vector) != self._dimension:
                    raise AppError("BGE-M3返回的稠密向量维度发生变化", 502)
                self._dimension = len(vector)
                rows.append({"dense": vector, "sparse": validate_sparse(sparse_row)})
            return rows

    async def embed_hybrid(self, texts):
        if not self.enabled:
            raise AppError("尚未配置本地BGE-M3模型目录", 503)
        if not texts:
            return []
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise AppError("BGE-M3输入必须是非空文本", 422)
        try:
            return await asyncio.to_thread(self._encode, list(texts))
        finally:
            if not self.keep_loaded:
                await asyncio.to_thread(self._unload)

    def _unload(self):
        import gc
        with self._lock:
            self.model = None
            gc.collect()

    async def embed(self, texts):
        return [row["dense"] for row in await self.embed_hybrid(texts)]
