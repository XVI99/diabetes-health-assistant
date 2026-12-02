"""Download the validated public revision and verify each LFS weight checksum."""

import hashlib
import json
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

ROOT = Path(__file__).resolve().parents[1]
REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
FILES = [
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "sentencepiece.bpe.model",
    "pytorch_model.bin",
    "sparse_linear.pt",
    "colbert_linear.pt",
    "config_sentence_transformers.json",
    "sentence_bert_config.json",
    "modules.json",
    "1_Pooling/config.json",
]


def main():
    target = ROOT / "artifacts/models/bge-m3"
    info = HfApi(token=False).model_info(
        "BAAI/bge-m3", revision=REVISION, files_metadata=True
    )
    snapshot_download(
        "BAAI/bge-m3",
        revision=REVISION,
        local_dir=target,
        allow_patterns=FILES,
        max_workers=3,
        token=False,
    )
    metadata = {item.rfilename: item for item in info.siblings}
    records = []
    for name in FILES:
        path = target / name
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        expected = metadata[name].lfs.sha256 if metadata[name].lfs else None
        if expected and digest != expected:
            raise ValueError("模型文件哈希不符：" + name)
        records.append(
            {
                "name": name,
                "size": path.stat().st_size,
                "sha256": digest,
                "lfs_verified": bool(expected),
            }
        )
    report = {
        "model": "BAAI/bge-m3",
        "revision": REVISION,
        "path": str(target),
        "status": "downloaded_and_checked",
        "files": records,
    }
    output = ROOT / "artifacts/external-integration/bge-download.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("BGE-M3固定版本的12个文件已下载并核对；权重和清单保存在Git忽略目录。")


if __name__ == "__main__":
    main()
