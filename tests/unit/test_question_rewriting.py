"""Prevent a model rewrite from assembling new values out of existing digits."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from diabetes_platform.domain.health.query import HealthQueryWorkflow
from diabetes_platform.domain.health.rewriting import preserves_user_numbers


@pytest.mark.parametrize(
    "original,rewritten,allowed",
    [
        ("1.0", "10.0", False),
        ("4和5", "45", False),
        ("6.8", "8.6", False),
        ("6.8", "6.8", True),
        ("6.8", "-6.8", False),
        ("85%", "85", False),
        ("６.８", "6.8", True),
    ],
)
def test_complete_values_cannot_be_recombined_or_changed(original, rewritten, allowed):
    assert (
        preserves_user_numbers(
            "它呢？", [{"role": "user", "text": original}], rewritten
        )
        is allowed
    )


def test_assistant_numbers_are_not_confirmed_personal_facts():
    history = [
        {"role": "user", "text": "空腹血糖是什么意思"},
        {"role": "assistant", "text": "合成的错误回答：你的数值是6.8"},
    ]
    assert not preserves_user_numbers("它呢？", history, "我的空腹血糖6.8是什么意思")
    assert preserves_user_numbers(
        "我补充的数值是6.8，它呢？", history, "空腹血糖6.8是什么意思"
    )


def test_workflow_falls_back_to_rule_question_when_model_invents_a_value():
    gateway = SimpleNamespace(
        generate=AsyncMock(
            return_value={"rewritten_question": "空腹血糖10.0是什么意思？"}
        )
    )
    workflow = HealthQueryWorkflow(SimpleNamespace(mode="live", gateway=gateway))
    result = asyncio.run(
        workflow.resolve(
            {
                "question": "它是什么意思？",
                "history": [{"role": "user", "text": "空腹血糖1.0"}],
            }
        )
    )
    assert gateway.generate.await_count == 1
    assert "10.0" not in result["resolution"]["rewritten_question"]
    assert result["resolution"]["rewrite_status"] == "rule_fallback_unconfirmed_numbers"
