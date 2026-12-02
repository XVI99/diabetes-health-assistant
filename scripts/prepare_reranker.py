"""Download a pinned official BGE reranker and verify every LFS weight hash."""

import argparse
import hashlib
import json
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--model",
        choices=["bge-reranker-base", "bge-reranker-large"],
        default="bge-reranker-base",
    )
    parser.add_argument("--revision", default="main")
    args = parser.parse_args()
    repository = "BAAI/" + args.model
    info = HfApi(token=False).model_info(
        repository, revision=args.revision, files_metadata=True
    )
    names = [
        item.rfilename
        for item in info.siblings
        if item.rfilename.endswith((".json", ".txt", ".model"))
    ]
    weight = (
        "model.safetensors"
        if any(item.rfilename == "model.safetensors" for item in info.siblings)
        else "pytorch_model.bin"
    )
    names.append(weight)
    target = ROOT / "artifacts/models" / args.model
    print(
        json.dumps(
            {"model": repository, "revision": info.sha, "status": "downloading"}
        ),
        flush=True,
    )
    snapshot_download(
        repository,
        revision=info.sha,
        local_dir=target,
        allow_patterns=names,
        max_workers=2,
        token=False,
    )
    records = []
    for item in info.siblings:
        if item.rfilename not in names:
            continue
        with (target / item.rfilename).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if item.lfs and digest != item.lfs.sha256:
            raise ValueError("Official weight SHA256 mismatch")
        records.append(
            {"file": item.rfilename, "sha256": digest, "lfs_verified": bool(item.lfs)}
        )
    report = {
        "model": repository,
        "revision": info.sha,
        "directory": str(target),
        "files": records,
        "status": "verified",
    }
    (target / "verified-manifest.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps({"model": repository, "status": "verified"}), flush=True)


if __name__ == "__main__":
    main()
