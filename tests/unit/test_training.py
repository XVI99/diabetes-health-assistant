# 第8阶段实现；对应讲解见 doc/08 阶段教程。
import json
from copy import deepcopy

import pytest
from diabetes_platform.domain.health.extraction_prompt import extraction_messages
from diabetes_platform.infrastructure.llm.release import check_release
from training.contracts import canonical, checkpoint_digest, clean_split, digest_bytes, prepare
from training.evaluation import compare, promotion_checks, score

from diabetes_platform.core.config import ROOT


def samples():
    return [
        json.loads(line)
        for line in (ROOT / "training/examples/reviewed.jsonl").read_text(encoding="utf-8").splitlines()
    ]


def test_review_group_disjointness_and_unknowns(tmp_path):
    rows = samples()
    result = clean_split(map(canonical, rows))
    groups = [{row["group_id"] for row in split} for split in result.values()]
    assert not (groups[0] & groups[1] or groups[0] & groups[2] or groups[1] & groups[2])
    assert result == clean_split(map(canonical, reversed(rows)))
    combined = [row for split in result.values() for row in split]
    assert all(row["prompt"] == extraction_messages(row["text"]) for row in combined)
    income = next(row for row in combined if row["id"] == "synthetic-income")
    assert income["target"]["features"]["Income"] is None
    unreviewed = deepcopy(rows)
    unreviewed[0]["approved"] = False
    with pytest.raises(ValueError):
        clean_split(map(canonical, unreviewed))
    manifest = prepare(ROOT / "training/examples/reviewed.jsonl", tmp_path / "dataset")
    assert manifest["synthetic_only"]
    with pytest.raises(ValueError):
        prepare(ROOT / "training/examples/reviewed.jsonl", tmp_path / "dataset")


def test_duplicate_leakage_and_conflicting_labels_rejected():
    rows = samples()
    duplicate = deepcopy(rows[0])
    duplicate["id"] = "duplicate"
    duplicate["group_id"] = "different-group"
    with pytest.raises(ValueError, match="groups"):
        clean_split(map(canonical, rows + [duplicate]))
    duplicate["group_id"] = rows[0]["group_id"]
    duplicate["target"]["features"]["BMI"] = 99
    with pytest.raises(ValueError, match="conflicting"):
        clean_split(map(canonical, rows + [duplicate]))


def test_evaluation_counts_invalid_and_false_fills(tmp_path):
    rows = [{**row, "target": row["target"]} for row in samples()]
    outputs = {"predictions": [{"id": row["id"], "output": canonical(row["target"])} for row in rows]}
    assert score(rows, outputs)["field_accuracy"] == 1
    changed = json.loads(outputs["predictions"][0]["output"])
    changed["features"]["Income"] = 1
    outputs["predictions"][0]["output"] = canonical(changed)
    outputs["predictions"][1]["output"] = "not JSON"
    result = score(rows, outputs)
    assert result["invalid"] == 1 and result["false_filled_unknowns"] == 1
    assert result["cases"] == len(rows) and result["field_accuracy"] < 1
    with pytest.raises(ValueError):
        score(rows, {"predictions": outputs["predictions"][:-1]})


def test_exact_comparison_gate_and_local_release_tamper(tmp_path):
    # Controlled contract fixture, not evidence of an actually trained model.
    rows = []
    for index in range(30):
        row = deepcopy(samples()[index % 9])
        row.update(id=str(index), group_id=str(index), origin="authorized_deidentified")
        rows.append(row)
    test = tmp_path / "test.jsonl"
    test.write_text("".join(canonical(row) + "\n" for row in rows), encoding="utf-8")
    candidate = {
        "test_sha256": digest_bytes(test.read_bytes()),
        "base": "controlled-base-hash",
        "adapter": "controlled-candidate-hash",
        "predictions": [{"id": row["id"], "output": canonical(row["target"])} for row in rows],
    }
    base = deepcopy(candidate)
    base["predictions"][0]["output"] = "invalid"
    base_path, candidate_path = tmp_path / "base.json", tmp_path / "candidate.json"
    base_path.write_text(canonical(base), encoding="utf-8")
    candidate_path.write_text(canonical(candidate), encoding="utf-8")
    report = compare(test, base_path, candidate_path)
    review = {
        "approved": True,
        "reviewer": "controlled-review",
        "candidate_predictions_sha256": report["candidate_predictions_sha256"],
        "test_sha256": report["test_sha256"],
    }
    assert all(promotion_checks(report, review).values())
    report["all_authorized_deidentified"] = False
    assert not all(promotion_checks(report, review).values())
    report["all_authorized_deidentified"] = True
    report_path = tmp_path / "report.json"
    report_path.write_text(canonical(report), encoding="utf-8")
    manifest = {
        "approved": True,
        "purpose": "extract",
        "served_model": "openai/test-extractor",
        "report": str(report_path),
        "report_sha256": digest_bytes(report_path.read_bytes()),
        "review": review,
    }
    release = tmp_path / "release.json"
    release.write_text(canonical(manifest), encoding="utf-8")
    assert check_release(release, "openai/test-extractor")
    with pytest.raises(ValueError):
        check_release(release, "openai/other")
    report_path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        check_release(release, "openai/test-extractor")


def test_checkpoint_digest_is_byte_bound(tmp_path):
    (tmp_path / "model.safetensors").write_bytes(b"controlled-test-weights")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    before = checkpoint_digest(tmp_path)
    (tmp_path / "model.safetensors").write_bytes(b"different-controlled-weights")
    assert before != checkpoint_digest(tmp_path)


def test_llamafactory_preserves_splits_and_excludes_test(tmp_path):
    from scripts.export_llamafactory import export

    prepare(ROOT / "training/examples/reviewed.jsonl", tmp_path / "prepared")
    result = export(tmp_path / "prepared", tmp_path / "llamafactory")
    assert result["test_exported"] is False
    assert not (tmp_path / "llamafactory/test.json").exists()
    info = json.loads((tmp_path / "llamafactory/dataset_info.json").read_text(encoding="utf-8"))
    assert set(info) == {"extraction_train", "extraction_validation"}


def test_shared_prompt_and_extraction_only_model_routing(monkeypatch):
    import asyncio
    import os
    from types import SimpleNamespace

    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm

    from diabetes_platform.infrastructure.llm.gateway import LLMGateway

    seen = []

    async def completion(**kwargs):
        seen.append(kwargs)
        content = (
            canonical(samples()[0]["target"])
            if kwargs["model"] == "openai/local-extractor"
            else '{"hypothesis":"retrieval-only"}'
        )
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    monkeypatch.setattr(litellm, "acompletion", completion)
    settings = SimpleNamespace(
        mode="live",
        model="openai/cloud-test",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="controlled-cloud-test-key",
        extract_model="openai/local-extractor",
        extract_base_url="http://127.0.0.1:8000/v1",
        extract_api_key="controlled-local-test-key",
    )
    gateway = LLMGateway(settings)
    asyncio.run(gateway.generate("extract", "我的BMI是23.75。", {}, []))
    asyncio.run(gateway.generate("hyde", "检索问题", {}, []))
    assert seen[0]["messages"] == extraction_messages("我的BMI是23.75。")
    assert seen[0]["api_base"] == settings.extract_base_url
    assert seen[1]["model"] == settings.model
    assert "chat_template_kwargs" in seen[0]["extra_body"] and "enable_thinking" in seen[1]["extra_body"]
