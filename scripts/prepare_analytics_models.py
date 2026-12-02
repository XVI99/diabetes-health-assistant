"""Prepare both Chinese BGE variants for real, local TEI inference."""

import gc
import hashlib
import json
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

ROOT = Path(__file__).resolve().parents[1]
MODELS = {
    "bge-base-zh-v1.5": "f03589ceff5aac7111bd60cfc7d497ca17ecac65",
    "bge-large-zh-v1.5": "79e7739b6ab944e86d6171e44d24c997fc1e0116",
}


def main():
    import torch
    from safetensors.torch import save_file

    torch.set_num_threads(2)
    reports = []
    for name, revision in MODELS.items():
        target = ROOT / "artifacts/models" / name
        info = HfApi(token=False).model_info(
            "BAAI/" + name, revision=revision, files_metadata=True
        )
        names = [
            file.rfilename
            for file in info.siblings
            if file.rfilename.endswith((".json", ".txt"))
            or file.rfilename == "pytorch_model.bin"
        ]
        snapshot_download(
            "BAAI/" + name,
            revision=revision,
            local_dir=target,
            allow_patterns=names,
            max_workers=2,
            token=False,
        )
        records = []
        for item in info.siblings:
            if item.rfilename not in names:
                continue
            path = target / item.rfilename
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if item.lfs and digest != item.lfs.sha256:
                raise ValueError("官方权重哈希不符：" + item.rfilename)
            records.append(
                {
                    "file": item.rfilename,
                    "sha256": digest,
                    "lfs_verified": bool(item.lfs),
                }
            )
        # These official revisions supply PyTorch weights. TEI consumes the same
        # tensors as safetensors; no quantization or training occurs here.
        converted = target / "model.safetensors"
        if not converted.exists():
            state = torch.load(
                target / "pytorch_model.bin",
                map_location="cpu",
                weights_only=True,
                mmap=True,
            )
            save_file(
                {key: value.contiguous() for key, value in state.items()},
                converted,
                metadata={"format": "pt"},
            )
            del state
            gc.collect()
        with converted.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        reports.append(
            {
                "model": "BAAI/" + name,
                "revision": revision,
                "files": records,
                "converted_safetensors_sha256": digest,
            }
        )
        print(json.dumps({"model": name, "status": "prepared"}), flush=True)
    report = ROOT / "artifacts/metadata-stack/model-manifest.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(reports, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
