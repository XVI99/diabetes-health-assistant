"""Noncooperative model and transaction-window regressions, using real repositories."""

import asyncio

import pytest

from scripts.experiment_assistant_races import (
    atomic_completion_case,
    claim_return_cancellation_case,
    competing_tasks_case,
    late_reply_case,
    transaction_case,
    watcher_nonreturning_gateway_case,
)


@pytest.mark.parametrize("action", ["forget", "cancel", "conversation_update", "request_cancel", "total_timeout"])
def test_late_model_response_cannot_commit_after_boundary_changes(tmp_path, action):
    report = asyncio.run(late_reply_case(tmp_path / action, action))
    assert report["passed"], report


def test_distinct_tasks_for_one_conversation_only_commit_one_turn(tmp_path):
    report = asyncio.run(competing_tasks_case(tmp_path / "competing"))
    assert report["passed"], report


@pytest.mark.parametrize("operation", ["checkpoint", "complete"])
def test_task_write_checks_conversation_revision_in_transaction(tmp_path, operation):
    report = asyncio.run(transaction_case(tmp_path / operation, operation))
    assert report["passed"], report


def test_message_insert_failure_rolls_back_task_and_conversation(tmp_path):
    report = asyncio.run(atomic_completion_case(tmp_path / "atomic"))
    assert report["passed"], report


def test_cancel_after_database_claim_cannot_leave_running_task(tmp_path):
    report = asyncio.run(claim_return_cancellation_case(tmp_path / "claim_return_cancellation"))
    assert report["passed"], report


def test_watcher_invalidates_nonreturning_gateway_without_waiting_for_deadline(tmp_path):
    report = asyncio.run(watcher_nonreturning_gateway_case(tmp_path / "watcher_nonreturning"))
    assert report["passed"], report
