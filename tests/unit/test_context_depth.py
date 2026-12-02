import copy
from pathlib import Path

import pytest

from diabetes_platform.core.errors import ModelUnavailable
from diabetes_platform.domain.health.context import fit_context, payload_messages
from diabetes_platform.infrastructure.llm.token_budget import ByteUpperBound


def test_parent_trimming_keeps_exact_hit_unit_and_provenance():
    hit = "实验字段：示例指标为 6.2 mmol/L，仅用于工程测试。"
    source = {
        "id": "hit",
        "text": "章节开头的无关背景。\n" * 500 + hit,
        "retrieved_text": hit,
        "page": 17,
        "section": "结果表",
        "version": "v2",
    }
    before = copy.deepcopy(source)
    fitted, kept, report = fit_context("说明", "示例指标数值", {}, [source], 1800)
    assert kept[0]["retrieved_text"] == hit and hit in kept[0]["text"]
    assert kept[0]["page"] == 17 and kept[0]["section"] == "结果表"
    assert kept[0]["version"] == "v2" and kept[0]["truncated"]
    assert report["evidence_selection"][0]["matched_chunk_preserved"]
    assert source == before and fitted["history"] == []


def test_oversized_matched_chunk_is_omitted_instead_of_broken():
    _, kept, report = fit_context(
        "说明",
        "问题",
        {},
        [
            {
                "id": "big",
                "text": "值及单位。" * 500,
                "retrieved_text": "值及单位。" * 500,
            }
        ],
        1000,
    )
    assert (
        kept == [] and report["evidence_selection"][0]["selection"] == "budget_excluded"
    )


def test_empty_evidence_is_not_used_as_answer_support():
    _, kept, report = fit_context("说明", "问题", {}, [{"id": "id_only"}], 2000)
    assert kept == [] and report["evidence_selection"][0]["kept"] is False


def test_history_relevance_and_selected_preferences_use_remaining_space():
    context = {
        "prediction": {"score": 0.24, "model_version": "test"},
        "preferences": [
            {"id": "a", "kind": "exercise", "content": "偏好步行", "version": 1},
            {"id": "b", "kind": "diet", "content": "偏好素食", "version": 1},
        ],
        "history": [
            {"role": "user", "text": "步行时我更喜欢室外，请保留这个上下文"},
            {"role": "user", "text": "无关话题" * 150},
        ],
    }
    original = copy.deepcopy(context)
    fitted, _, report = fit_context("说明", "步行如何安排", context, [], 1100)
    assert fitted["history"] == context["history"][:1]
    assert [p["kind"] for p in fitted["preferences"]] == ["exercise"]
    assert fitted["prediction"] == context["prediction"] and context == original
    assert report["history_indices"] == [0]


def test_token_budget_counts_system_json_and_generation_allowance():
    counter = ByteUpperBound()
    fitted, sources, report = fit_context(
        "系统",
        "问题",
        {},
        [{"id": "s", "text": "完整短句。\n" * 500}],
        10000,
        max_tokens=1200,
        token_counter=counter,
    )
    assert (
        report["tokens"]["used"]
        == counter(payload_messages("系统", "问题", fitted, sources))
        <= 1200
    )
    assert report["tokens"]["exact_for_configured_template"] is False
    assert sources
    with pytest.raises(ModelUnavailable):
        fit_context(
            "系统",
            "问题",
            {"questionnaire": ["完整确认值" * 300]},
            [],
            50000,
            max_tokens=500,
            token_counter=counter,
        )


@pytest.mark.skipif(
    not (
        Path(__file__).resolve().parents[2]
        / "artifacts/models/qwen-context-tokenizer/tokenizer.json"
    ).exists(),
    reason="Optional downloaded public tokenizer assets are not required by default deployment",
)
def test_real_local_chat_counter_counts_ids_not_batch_encoding_keys():
    from diabetes_platform.infrastructure.llm.token_budget import context_counter

    directory = (
        Path(__file__).resolve().parents[2] / "artifacts/models/qwen-context-tokenizer"
    )
    counter = context_counter(str(directory))
    messages = [
        {"role": "system", "content": "说明"},
        {"role": "user", "content": "这是测试文本" * 100},
    ]
    assert counter(messages) > 100
    assert counter.exact and "local_chat_template" in counter.name
