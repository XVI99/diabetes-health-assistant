# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Export existing reviewed split membership; never let a training UI re-split the test set."""

import argparse
import json
from pathlib import Path

from training.contracts import digest_bytes


def export(data, output):
    if output.exists():
        raise ValueError("new LlamaFactory dataset directory required")
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    payloads, info = {}, {}
    for split in ("train", "validation"):
        raw = (data / f"{split}.jsonl").read_bytes()
        if digest_bytes(raw) != manifest["splits"][split]["sha256"]:
            raise ValueError("reviewed split bytes changed")
        rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        payloads[split] = [{"messages": row["prompt"] + row["completion"]} for row in rows]
        info["extraction_" + split] = {
            "file_name": split + ".json",
            "formatting": "sharegpt",
            "columns": {"messages": "messages"},
            "tags": {
                "role_tag": "role",
                "content_tag": "content",
                "user_tag": "user",
                "assistant_tag": "assistant",
                "system_tag": "system",
            },
        }
    output.mkdir(parents=True)
    for split, rows in payloads.items():
        (output / f"{split}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "dataset_info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    return {"train": len(payloads["train"]), "validation": len(payloads["validation"]), "test_exported": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export(args.data, args.output)))
