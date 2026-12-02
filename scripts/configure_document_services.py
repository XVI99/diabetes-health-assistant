"""Explicitly enable the validated local document stack, preserving the LLM key."""

import json
import secrets
import shutil
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values, set_key

ROOT = Path(__file__).resolve().parents[1]
REVISION = "5617a9f61b028005a4858fdac845db406aefb181"


def main():
    runtime = ROOT / "artifacts" / "external-integration"
    runtime.mkdir(parents=True, exist_ok=True)
    model_dir = ROOT / "artifacts/models/bge-m3"
    if not (model_dir / "pytorch_model.bin").is_file():
        raise SystemExit("请先按第三阶段教程准备真实BGE-M3权重。")
    env_file = ROOT / ".env"
    current = dotenv_values(env_file)
    if not current.get("LLM_API_KEY"):
        raise SystemExit("请先在本机.env中配置LLM_API_KEY；本脚本不提供或输出密钥。")
    if current.get("LLM_MODEL", "openai/qwen3.8-flash") != "openai/qwen3.8-flash":
        raise SystemExit("本机视觉联调只验证了qwen3.8-flash；其他模型请先单独验证。")
    local_blobs = ROOT / "artifacts/knowledge_uploads"
    if (
        not current.get("MINIO_ENDPOINT")
        and local_blobs.exists()
        and any(local_blobs.iterdir())
    ):
        raise SystemExit(
            "检测到本地上传对象；先按第三阶段说明迁移并核对原key，不能直接切换到空桶。"
        )
    private = runtime / "services.env"
    if not private.exists():
        private.write_text(
            "MINIO_ROOT_USER=diabetes_" + secrets.token_hex(8) + "\n"
            "MINIO_ROOT_PASSWORD=" + secrets.token_urlsafe(36) + "\n",
            encoding="utf-8",
        )
    values = dotenv_values(private)
    if not values.get("MINIO_ROOT_USER") or not values.get("MINIO_ROOT_PASSWORD"):
        raise SystemExit("本机MinIO配置不完整；未修改应用配置。")
    backup = runtime / ("app-env-before-" + uuid4().hex[:10] + ".env")
    shutil.copy2(env_file, backup)
    updates = {
        "LLM_MODE": "live",
        "EMBEDDING_BACKEND": "bge_m3",
        "BGE_M3_MODEL_DIR": model_dir.as_posix(),
        "BGE_M3_DEVICE": "cpu",
        "BGE_M3_REVISION": REVISION,
        "VISION_MODEL": "openai/qwen3.8-flash",
        "VISION_BASE_URL": current.get("LLM_BASE_URL")
        or "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "VISION_API_KEY": "",
        "QDRANT_URL": "http://127.0.0.1:16333",
        "MINERU_URL": "http://127.0.0.1:18000",
        "MINERU_API_KEY": "",
        "MINERU_TIER": "basic",
        "MINIO_ENDPOINT": "127.0.0.1:19000",
        "MINIO_ACCESS_KEY": values["MINIO_ROOT_USER"],
        "MINIO_SECRET_KEY": values["MINIO_ROOT_PASSWORD"],
        "MINIO_BUCKET": "public-knowledge",
        "MINIO_SECURE": "0",
        "OMP_NUM_THREADS": "2",
        "TOKENIZERS_PARALLELISM": "false",
    }
    for key, value in updates.items():
        set_key(env_file, key, value)
    mineru_home = runtime / "mineru-home"
    mineru_home.mkdir(exist_ok=True)
    config = mineru_home / "config.yaml"
    if not config.exists():
        config.write_text(
            "model:\n  source: local\n  base_dir: "
            + json.dumps((ROOT / "artifacts/models/mineru").as_posix())
            + "\n  small_backend: onnx\n",
            encoding="utf-8",
        )
    print("已启用本机文档服务配置；原.env已备份到忽略目录，LLM密钥保持原值。")


if __name__ == "__main__":
    main()
