# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Reviewed examples and deterministic, group-disjoint splits. No training dependency."""

import hashlib
import json
import unicodedata

from diabetes_platform.domain.health.extraction import validate_candidate
from diabetes_platform.domain.health.extraction_prompt import PROMPT_VERSION, extraction_messages
from diabetes_platform.schemas.personal import ExtractionContent
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Example(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=80)
    group_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=4000)
    target: ExtractionContent
    origin: str = Field(pattern="^(synthetic|authorized_deidentified)$")
    provenance: str = Field(min_length=5, max_length=300)
    reviewed_by: str = Field(min_length=1, max_length=80)
    approved: bool

    @model_validator(mode="after")
    def reviewed(self):
        if not self.approved or not self.text.strip() or not self.reviewed_by.strip():
            raise ValueError("Only explicitly reviewed examples can enter this pipeline")
        validate_candidate(self.target.model_dump())
        return self


def digest_bytes(value):
    return hashlib.sha256(value).hexdigest()


def checkpoint_digest(root):
    hashes = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in {".json", ".safetensors", ".model"} and path.name != "training_run.json":
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1_048_576), b""):
                    digest.update(block)
            hashes[path.relative_to(root).as_posix()] = digest.hexdigest()
    if not hashes or not any(name.endswith(".safetensors") for name in hashes):
        raise ValueError("a local safetensors checkpoint is required")
    return digest_bytes(canonical(hashes).encode())


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def clean_split(lines):
    unique, texts, identifiers = [], {}, set()
    for line in lines:
        row = Example.model_validate_json(line)
        if row.id in identifiers:
            raise ValueError("duplicate example ID")
        identifiers.add(row.id)
        normalized = unicodedata.normalize("NFKC", row.text).casefold()
        fingerprint = digest_bytes(" ".join(normalized.split()).encode())
        if fingerprint in texts:
            previous = texts[fingerprint]
            if previous.group_id != row.group_id:
                raise ValueError("duplicate input spans different groups; merge its group manually before splitting")
            if previous.target != row.target:
                raise ValueError("duplicate input has conflicting labels")
            continue
        texts[fingerprint] = row
        unique.append(row)
    groups = sorted({row.group_id for row in unique}, key=lambda name: digest_bytes(name.encode()))
    if len(groups) < 3:
        raise ValueError("need at least three independent groups, not three paraphrases of one case")
    train_count = max(1, min(len(groups) - 2, int(len(groups) * 0.8)))
    validation_count = max(1, min(len(groups) - train_count - 1, int(len(groups) * 0.1)))
    membership = {}
    for index, group in enumerate(groups):
        membership[group] = (
            "train" if index < train_count else "validation" if index < train_count + validation_count else "test"
        )
    result = {name: [] for name in ("train", "validation", "test")}
    for row in sorted(unique, key=lambda item: item.id):
        messages = extraction_messages(row.text)
        result[membership[row.group_id]].append(
            {
                "id": row.id,
                "group_id": row.group_id,
                "text": row.text,
                "target": row.target.model_dump(),
                "prompt": messages,
                "completion": [{"role": "assistant", "content": canonical(row.target.model_dump())}],
                "origin": row.origin,
            }
        )
    return result


def prepare(source, target):
    if target.exists():
        raise ValueError("output must be new; do not overwrite a reviewed dataset")
    if source.stat().st_size > 50_000_000:
        raise ValueError("dataset exceeds the tutorial limit")
    raw = source.read_bytes()
    splits = clean_split(line for line in raw.decode("utf-8-sig").splitlines() if line.strip())
    target.mkdir(parents=True)
    manifest = {
        "prompt_version": PROMPT_VERSION,
        "source_sha256": digest_bytes(raw),
        "splits": {},
        "synthetic_only": True,
    }
    for name, rows in splits.items():
        payload = "".join(canonical(row) + "\n" for row in rows).encode()
        (target / f"{name}.jsonl").write_bytes(payload)
        manifest["splits"][name] = {
            "rows": len(rows),
            "groups": len({row["group_id"] for row in rows}),
            "sha256": digest_bytes(payload),
        }
        manifest["synthetic_only"] &= all(row["origin"] == "synthetic" for row in rows)
    (target / "manifest.json").write_text(canonical(manifest), encoding="utf-8")
    return manifest
