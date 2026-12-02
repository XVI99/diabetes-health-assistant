"""Download public tokenizer assets only, pinned to the resolved repository commit."""

import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

REPO = "Qwen/Qwen2.5-7B-Instruct"
TARGET = Path(__file__).resolve().parents[1] / "artifacts/models/qwen-context-tokenizer"


def main():
    with urlopen("https://huggingface.co/api/models/" + REPO, timeout=30) as response:
        revision = json.load(response)["sha"]
    TARGET.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in (
        "config.json",
        "tokenizer_config.json",
        "tokenizer.json",
        "vocab.json",
        "merges.txt",
    ):
        with urlopen(
            f"https://huggingface.co/{REPO}/resolve/{revision}/{name}", timeout=30
        ) as response:
            data = response.read(20_000_001)
        if len(data) > 20_000_000:
            raise ValueError("Tokenizer asset exceeded bounded download size")
        (TARGET / name).write_bytes(data)
        files[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    (TARGET / "download-manifest.json").write_text(
        json.dumps(
            {
                "repo": REPO,
                "revision": revision,
                "files": files,
                "weights_downloaded": False,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(json.dumps({"repo": REPO, "revision": revision, "files": len(files)}))


if __name__ == "__main__":
    main()
