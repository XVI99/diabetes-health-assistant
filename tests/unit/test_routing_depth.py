from types import SimpleNamespace
from uuid import uuid4

import pytest

from diabetes_platform.agents.health_assistant import compile_plan
from diabetes_platform.domain.health.rewriting import rewrite_verdict
from diabetes_platform.domain.health.routing import route_question
from diabetes_platform.schemas.assistant import AssistantRequest


@pytest.mark.parametrize(
    "question,route",
    [
        ("BMI是什么？", "knowledge"),
        ("请讲解运动记录这个功能", "knowledge"),
        ("查询上月BMI趋势", "personal"),
        ("查一下本周的BMI平均值", "personal"),
        ("近一个月BMI曲线", "personal"),
        ("最近30天运动记录", "personal"),
        ("比较最近两次BMI，再给运动建议", "combined"),
        ("不要查询我的历史，解释BMI是什么", "knowledge"),
        ("不要查询我的历史", "clarify"),
    ],
)
def test_routes_are_scope_aware(question, route):
    assert route_question(question)["route"] == route


def test_model_intent_cannot_invent_private_access_or_enable_preferences():
    request = AssistantRequest(question="BMI是什么", conversation_id=uuid4())
    intent = SimpleNamespace(
        analysis=True, knowledge=True, use_preferences=True, needs_clarification=False
    )
    plan = compile_plan(request, intent=intent)
    assert plan["tools"] == ["answer_with_evidence"]
    assert plan["routing"]["model_disagreed"]


@pytest.mark.parametrize(
    "question,candidate,reason",
    [
        (
            "最近30天BMI为29.3，怎么理解？",
            "最近7天BMI为29.3，怎么理解？",
            "dropped_time",
        ),
        ("BMI为29.3，怎么理解？", "BMI为23.9，怎么理解？", "introduced_number"),
        ("比较本月和上月BMI", "比较本月BMI", "dropped_time"),
        ("最近30天BMI趋势", "最近30天血压趋势", "dropped_metric"),
        (
            "我没有高血压，这个指标是什么意思？",
            "我有高血压，血压是什么意思？",
            "changed_negative_or_only_condition",
        ),
        (
            "仅解释BMI，不查询历史",
            "解释BMI并查询历史",
            "changed_negative_or_only_condition",
        ),
    ],
)
def test_rewriting_preserves_current_constraints(question, candidate, reason):
    result = rewrite_verdict(question, [], candidate, ["bmi", "blood_pressure"])
    assert not result["accepted"] and reason in result["reasons"]


def test_rewrite_can_resolve_confirmed_reference_without_new_personal_values():
    result = rewrite_verdict(
        "它是什么意思？",
        [{"role": "user", "text": "BMI是什么？"}],
        "BMI是什么意思？",
        ["bmi"],
    )
    assert result["accepted"], result
    result = rewrite_verdict(
        "BMI为29.3，这意味着什么？",
        [{"role": "assistant", "text": "血糖9.2"}],
        "BMI为29.3、血糖9.2，这意味着什么？",
        ["bmi"],
    )
    assert not result["accepted"]


@pytest.mark.parametrize(
    "question,candidate",
    [
        ("我的BMI为25，血糖为6.2", "我的BMI为6.2，血糖为25"),
        ("年龄45岁，BMI为25", "年龄25岁，BMI为45"),
        ("血糖为6.2 mmol/L", "血糖为6.2 mg/dL"),
        ("2026-10-01至2026-10-20的BMI", "2026-10-20至2026-10-01的BMI"),
    ],
)
def test_rewrite_does_not_accept_swapped_existing_values_or_units(question, candidate):
    result = rewrite_verdict(question, [], candidate, ["bmi", "glucose"])
    assert not result["accepted"], result
