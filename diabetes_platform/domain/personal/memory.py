"""Explicit, local preference memory. Conversation excerpts are never medical facts."""

import re

from sqlalchemy import select

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.personal.memory_selection import select_memories
from diabetes_platform.infrastructure.database.assistant import profiles, summaries
from diabetes_platform.infrastructure.database.models import conversations, messages


class MemoryService:
    def __init__(self, repository):
        self.repository = repository

    def propose(self, text):
        # Suggestions are transient, not durable memory. No LLM, inference or diagnosis.
        if not re.search(r"记住|记一下|以后|今后", text) or not re.search(
            r"我|以后|今后", text
        ):
            return {
                "candidates": [],
                "message": "请明确希望记住的本人偏好或目标；也可在表单中逐项填写。",
            }
        if re.search(
            r"朋友|家人|同事|父亲|母亲|他|她|假如|假设|例如|引用|确诊|患有|药|检查值|血糖|血压",
            text,
        ):
            return {
                "candidates": [],
                "message": "不从他人、假设或医疗事实中自动建立偏好，请核对后手动填写。",
            }
        kind = (
            "answer_style"
            if re.search(r"回答|简短|详细|通俗|解释", text)
            else "exercise"
            if re.search(r"运动|步行|跑步|游泳|骑车", text)
            else "diet"
            if re.search(r"饮食|口味|食物|素食", text)
            else "goal"
            if re.search(r"目标|希望|计划", text)
            else None
        )
        if kind is None:
            return {
                "candidates": [],
                "message": "暂不能确定记忆类型，请选择偏好或目标后确认。",
            }
        return {
            "candidates": [{"kind": kind, "content": text.strip()[:240]}],
            "message": "这里只提出候选，核对、勾选保存同意后才会记住。",
        }

    def recall(self, user_id, question, *, include_all=False):
        profile = self.repository.profile(user_id)
        selected, selection = select_memories(
            profile["items"], question, include_all=include_all
        )
        return {
            **profile,
            "items": selected,
            "selection": selection,
        }

    def history(self, user_id, conversation_id):
        """Recent full messages + bounded, extractive index of earlier USER topics.

        No generated diagnosis/fact extraction; source IDs and revisions permit invalidation.
        """
        store = self.repository.store
        conversation = store.conversation(user_id, conversation_id)
        profile = self.repository.profile(user_id)
        with store.engine.connect() as connection:
            cached = (
                connection.execute(
                    select(summaries).where(
                        summaries.c.conversation_id == conversation_id,
                        summaries.c.user_id == user_id,
                        summaries.c.conversation_revision == conversation["revision"],
                        summaries.c.profile_revision == profile["revision"],
                    )
                )
                .mappings()
                .first()
            )
            rows = list(
                connection.execute(
                    select(messages)
                    .where(messages.c.conversation_id == conversation_id)
                    .order_by(messages.c.sequence.desc())
                    .limit(60)
                ).mappings()
            )[::-1]
        recent, budget = [], 6000
        for row in reversed(rows[-12:]):
            content = row["content"]
            if row["role"] == "assistant" and content.get("status") not in {
                "available",
                "demo_excerpt",
            }:
                continue
            text = content.get("text", content.get("answer", ""))
            if len(text) > budget:
                break
            recent.insert(0, {"role": row["role"], "text": text})
            budget -= len(text)
        if cached:
            summary = cached["content"]
        else:
            older = [row for row in rows[:-12] if row["role"] == "user"][-6:]
            summary = {
                "kind": "earlier_user_topics",
                "not_health_evidence": True,
                "items": [
                    {
                        "source_message_id": row["id"],
                        "text": row["content"].get("text", "")[:120],
                    }
                    for row in older
                ],
            }
            from sqlalchemy import delete, insert, update

            with store.engine.begin() as connection:
                locked = connection.execute(
                    update(profiles)
                    .where(
                        profiles.c.user_id == user_id,
                        profiles.c.revision == profile["revision"],
                    )
                    .values(revision=profiles.c.revision)
                )
                current_revision = connection.scalar(
                    select(conversations.c.revision).where(
                        conversations.c.id == conversation_id,
                        conversations.c.user_id == user_id,
                    )
                )
                if locked.rowcount != 1 or current_revision != conversation["revision"]:
                    raise AppError("会话或个人记忆已变化，请重新读取上下文", 409)
                connection.execute(
                    delete(summaries).where(
                        summaries.c.conversation_id == conversation_id
                    )
                )
                connection.execute(
                    insert(summaries).values(
                        conversation_id=conversation_id,
                        user_id=user_id,
                        conversation_revision=conversation["revision"],
                        profile_revision=profile["revision"],
                        content=summary,
                    )
                )
        return {
            "history": recent,
            "conversation_summary": summary if summary["items"] else None,
        }
