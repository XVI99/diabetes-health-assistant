import pytest

from diabetes_platform.domain.personal.memory_selection import select_memories


def preference(kind, *, version=1, expires=200, content=None):
    return {
        "id": f"{kind}-{version}",
        "kind": kind,
        "version": version,
        "confirmed_at": 100,
        "expires_at": expires,
        "content": content or kind,
    }


def test_selective_memory_preserves_relevant_style_and_excludes_unrelated_domains():
    items = [preference(kind) for kind in ("exercise", "diet", "goal", "answer_style")]
    selected, report = select_memories(items, "饮食如何安排？", now=150)
    assert {row["kind"] for row in selected} == {"diet", "answer_style"}
    assert report["rejected"]["irrelevant"] == 2
    all_items, _ = select_memories(items, "饮食如何安排？", include_all=True, now=150)
    assert len(all_items) == 4


def test_expired_and_superseded_items_cannot_leak_back_via_all_mode():
    items = [
        preference("exercise", version=1, content="旧偏好跑步"),
        preference("exercise", version=2, content="新偏好步行"),
        preference("diet", expires=150, content="到期的饮食偏好"),
    ]
    for all_mode in (False, True):
        selected, report = select_memories(
            items, "运动饮食建议", include_all=all_mode, now=150
        )
        assert [row["content"] for row in selected] == ["新偏好步行"]
        assert report["rejected"]["expired"] == report["rejected"]["superseded"] == 1


def test_weight_question_can_use_diet_and_exercise_without_discarding_owner_preferences():
    selected, _ = select_memories(
        [preference("exercise"), preference("diet")], "解释BMI变化", now=150
    )
    assert {row["kind"] for row in selected} == {"exercise", "diet"}


def test_memory_selection_is_stable_bounded_and_does_not_mutate_input():
    items = [preference(kind) for kind in ("exercise", "diet", "goal", "answer_style")]
    selected, _ = select_memories(items, "结合我的BMI给管理建议", limit=2, now=150)
    assert len(selected) == 2
    assert len(items) == 4
    assert (
        selected
        == select_memories(
            list(reversed(items)), "结合我的BMI给管理建议", limit=2, now=150
        )[0]
    )
    with pytest.raises(ValueError):
        select_memories(items, "建议", limit=0, now=150)
