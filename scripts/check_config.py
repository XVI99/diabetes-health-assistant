"""Validate configuration without loading models or printing credentials."""

import argparse
import json
from importlib.metadata import version
from pathlib import Path

from diabetes_platform.core.config import Settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, help="叠加到默认配置上的YAML文件")
    parser.add_argument(
        "--no-env", action="store_true", help="不读取.env；系统环境变量仍然优先"
    )
    args = parser.parse_args()
    try:
        settings = Settings(
            config_file=args.config, env_file=False if args.no_env else None
        )
    except ValueError as error:
        parser.exit(2, f"配置检查失败：{error}\n")
    print(
        json.dumps(
            {
                "status": "valid",
                "loader": "OmegaConf",
                "version": version("omegaconf"),
                "config_files": [str(path) for path in settings.config_files],
                "mode": settings.mode,
                "model": settings.model,
                "embedding_backend": settings.embedding_backend,
                "configured_services": {
                    "qdrant": bool(settings.qdrant_url),
                    "langfuse": settings.langfuse_enabled,
                    "ingestion_backend": settings.ingestion_backend,
                    "elasticsearch": bool(settings.elasticsearch_url),
                    "tei_base": bool(settings.tei_base_url),
                    "tei_large": bool(settings.tei_large_url),
                    "mineru": bool(settings.mineru_url),
                    "minio": bool(settings.minio_endpoint),
                },
                "parameters": {
                    "llm_request_timeout": settings.llm_request_timeout,
                    "llm_total_timeout": settings.llm_total_timeout,
                    "llm_max_tokens": settings.llm_max_tokens,
                    "embedding_batch_size": settings.embedding_batch_size,
                    "tei_batch_size": settings.tei_batch_size,
                    "rrf_k": settings.retrieval_rrf_k,
                    "candidate_limit": settings.retrieval_candidate_limit,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
