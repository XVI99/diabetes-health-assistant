# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Verify a local operator-controlled gate, not a digital signature or clinical certificate."""

import hashlib
import json
from pathlib import Path


def check_release(path, served_model):
    from training.evaluation import promotion_checks

    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    if (
        manifest.get("approved") is not True
        or manifest.get("purpose") != "extract"
        or manifest.get("served_model") != served_model
    ):
        raise ValueError("extractor release identity/purpose does not match")
    raw = Path(manifest["report"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest["report_sha256"]:
        raise ValueError("extractor comparison report changed")
    if not all(promotion_checks(json.loads(raw), manifest["review"]).values()):
        raise ValueError("extractor release checks no longer pass")
    return manifest
