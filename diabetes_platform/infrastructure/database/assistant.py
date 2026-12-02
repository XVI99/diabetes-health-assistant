"""Persistent private memories and task checkpoints, sharing the existing database.

No personal vectors or remote checkpointer. Mutations invalidate derived task data.
"""

import time
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Column,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    case,
    delete,
    insert,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from diabetes_platform.core.errors import AppError

from .models import conversations, messages, metadata

profiles = Table(
    "assistant_profiles",
    metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("revision", Integer, nullable=False, default=0),
)
memories = Table(
    "assistant_memories",
    metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("kind", String(20), primary_key=True),
    Column("id", String(36), nullable=False),
    Column("content", Text, nullable=False),
    Column("version", Integer, nullable=False),
    Column("confirmed_at", Integer, nullable=False),
    Column("expires_at", Integer, nullable=False),
)
summaries = Table(
    "assistant_summaries",
    metadata,
    Column(
        "conversation_id",
        ForeignKey("conversations.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("conversation_revision", Integer, nullable=False),
    Column("profile_revision", Integer, nullable=False),
    Column("content", JSON, nullable=False),
)
tasks = Table(
    "assistant_tasks",
    metadata,
    Column("id", String(36), primary_key=True),
    Column(
        "user_id",
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column(
        "conversation_id",
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("conversation_revision", Integer, nullable=False),
    Column("profile_revision", Integer, nullable=False),
    Column("revision", Integer, nullable=False, default=0),
    Column("status", String(30), nullable=False),
    Column("question", Text, nullable=False),
    Column("plan", JSON, nullable=False),
    Column("checkpoints", JSON, nullable=False),
    Column("result", JSON),
    Column("token", String(36)),
    Column("lease_until", Integer, nullable=False, default=0),
    Column("created_at", Integer, nullable=False),
    Column("updated_at", Integer, nullable=False),
)


class AssistantRepository:
    def __init__(self, store):
        self.store, self.engine = store, store.engine

    def _ensure(self, connection, user_id):
        connection.execute(
            sqlite_insert(profiles)
            .values(user_id=user_id, revision=0)
            .on_conflict_do_nothing()
        )
        return connection.scalar(
            select(profiles.c.revision).where(profiles.c.user_id == user_id)
        )

    def profile(self, user_id):
        with self.engine.begin() as connection:
            revision = self._ensure(connection, user_id)
            expired = connection.execute(
                delete(memories).where(
                    memories.c.user_id == user_id,
                    memories.c.expires_at <= int(time.time()),
                )
            )
            if expired.rowcount:
                revision += 1
                connection.execute(
                    update(profiles)
                    .where(profiles.c.user_id == user_id)
                    .values(revision=revision)
                )
                self._invalidate(connection, user_id)
            rows = (
                connection.execute(
                    select(memories)
                    .where(
                        memories.c.user_id == user_id,
                        memories.c.expires_at > int(time.time()),
                    )
                    .order_by(memories.c.kind)
                )
                .mappings()
                .all()
            )
        return {"revision": revision, "items": [dict(row) for row in rows]}

    def _invalidate(self, connection, user_id):
        connection.execute(delete(summaries).where(summaries.c.user_id == user_id))
        connection.execute(
            update(tasks)
            .where(tasks.c.user_id == user_id)
            .values(
                status="invalidated",
                question="",
                plan={},
                checkpoints={},
                result=None,
                token=None,
                lease_until=0,
                revision=tasks.c.revision + 1,
                updated_at=int(time.time()),
            )
        )
        # Generated messages may contain a forgotten preference. Remove derived text,
        # keeping message positions so the conversation's optimistic sequence stays valid.
        rows = connection.execute(
            select(messages.c.id, messages.c.content)
            .join(conversations, conversations.c.id == messages.c.conversation_id)
            .where(conversations.c.user_id == user_id, messages.c.role == "assistant")
        ).mappings()
        for row in rows:
            if row["content"].get("_uses_memory") or row["content"].get(
                "_assistant_task_id"
            ):
                connection.execute(
                    update(messages)
                    .where(messages.c.id == row["id"])
                    .values(
                        content={
                            "status": "unavailable",
                            "answer": "个人资料或记忆已变化，相关历史回答已清除，请重新提问。",
                        }
                    )
                )
        from .knowledge_tables import answer_traces

        for trace in connection.execute(
            select(answer_traces.c.id, answer_traces.c.result).where(
                answer_traces.c.owner_id == user_id
            )
        ).mappings():
            if trace["result"].get("_uses_memory"):
                connection.execute(
                    delete(answer_traces).where(answer_traces.c.id == trace["id"])
                )

    def write_memory(self, user_id, body):
        now = int(time.time())
        with self.engine.begin() as connection:
            revision = self._ensure(connection, user_id)
            changed = connection.execute(
                update(profiles)
                .where(
                    profiles.c.user_id == user_id,
                    profiles.c.revision == body.expected_revision,
                )
                .values(revision=profiles.c.revision + 1)
            )
            if changed.rowcount != 1 or revision != body.expected_revision:
                raise AppError("个人记忆已变化，请刷新后重新确认", 409)
            old = (
                connection.execute(
                    select(memories).where(
                        memories.c.user_id == user_id, memories.c.kind == body.kind
                    )
                )
                .mappings()
                .first()
            )
            value = {
                "user_id": user_id,
                "kind": body.kind,
                "id": old["id"] if old else str(uuid4()),
                "content": body.content,
                "version": old["version"] + 1 if old else 1,
                "confirmed_at": now,
                "expires_at": now + body.expires_in_days * 86400,
            }
            connection.execute(
                delete(memories).where(
                    memories.c.user_id == user_id, memories.c.kind == body.kind
                )
            )
            connection.execute(insert(memories).values(**value))
            self._invalidate(connection, user_id)
        return self.profile(user_id)

    def forget(self, user_id, kind, expected_revision):
        with self.engine.begin() as connection:
            self._ensure(connection, user_id)
            changed = connection.execute(
                update(profiles)
                .where(
                    profiles.c.user_id == user_id,
                    profiles.c.revision == expected_revision,
                )
                .values(revision=profiles.c.revision + 1)
            )
            if changed.rowcount != 1:
                raise AppError("个人记忆已变化，请刷新后重试", 409)
            connection.execute(
                delete(memories).where(
                    memories.c.user_id == user_id, memories.c.kind == kind
                )
            )
            self._invalidate(connection, user_id)
        return self.profile(user_id)

    def create_task(self, user_id, conversation_id, question, plan):
        conversation = self.store.conversation(user_id, conversation_id)
        profile = self.profile(user_id)
        now = int(time.time())
        row = {
            "id": str(uuid4()),
            "user_id": user_id,
            "conversation_id": conversation_id,
            "conversation_revision": conversation["revision"],
            "profile_revision": profile["revision"],
            "revision": 0,
            "status": "planned",
            "question": question,
            "plan": plan,
            "checkpoints": {},
            "result": None,
            "token": None,
            "lease_until": 0,
            "created_at": now,
            "updated_at": now,
        }
        with self.engine.begin() as connection:
            connection.execute(insert(tasks).values(**row))
        return self.task(user_id, row["id"])

    def task(self, user_id, task_id):
        self.profile(
            user_id
        )  # Expiration invalidates derived results even on direct task reads.
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(tasks).where(
                        tasks.c.id == task_id, tasks.c.user_id == user_id
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise AppError("助手任务不存在", 404)
        value = dict(row)
        # Expired execution is never silently replayed. HTTP clients must explicitly resume.
        if value["status"] == "running" and value["lease_until"] <= int(time.time()):
            with self.engine.begin() as connection:
                connection.execute(
                    update(tasks)
                    .where(
                        tasks.c.id == task_id,
                        tasks.c.user_id == user_id,
                        tasks.c.revision == value["revision"],
                        tasks.c.token == value["token"],
                    )
                    .values(
                        status="interrupted",
                        token=None,
                        lease_until=0,
                        revision=value["revision"] + 1,
                    )
                )
            return self.task(user_id, task_id)
        return value

    def list_tasks(self, user_id):
        with self.engine.connect() as connection:
            rows = (
                connection.execute(
                    select(tasks.c.id)
                    .where(tasks.c.user_id == user_id)
                    .order_by(tasks.c.created_at.desc(), tasks.c.id)
                    .limit(30)
                )
                .scalars()
                .all()
            )
        return [self.public(self.task(user_id, task_id)) for task_id in rows]

    @staticmethod
    def public(row):
        return {
            key: value
            for key, value in row.items()
            if key not in {"token", "lease_until", "user_id"}
        }

    def claim(self, user_id, task_id, expected_revision):
        row = self.task(user_id, task_id)
        if row["revision"] != expected_revision:
            raise AppError("任务已变化，请刷新后确认", 409)
        if row["status"] == "completed":
            return None
        if row["status"] not in {"planned", "waiting_consent", "interrupted", "failed"}:
            raise AppError("任务正在执行或已失效，请重新规划", 409)
        self.check_current(row)
        token = str(uuid4())
        with self.engine.begin() as connection:
            result = connection.execute(
                update(tasks)
                .where(
                    tasks.c.id == task_id,
                    tasks.c.user_id == user_id,
                    tasks.c.revision == expected_revision,
                    tasks.c.status == row["status"],
                )
                .values(
                    status="running",
                    token=token,
                    lease_until=int(time.time()) + 300,
                    revision=expected_revision + 1,
                    updated_at=int(time.time()),
                )
            )
            if result.rowcount != 1:
                raise AppError("任务已被其他请求处理", 409)
        return token

    def check_current(self, row):
        conversation = self.store.conversation(row["user_id"], row["conversation_id"])
        profile = self.profile(row["user_id"])
        if (
            conversation["revision"] != row["conversation_revision"]
            or profile["revision"] != row["profile_revision"]
        ):
            raise AppError("会话或个人记忆已变化，请重新规划", 409)
        used_ids = row["checkpoints"].get("memory_ids", [])
        if used_ids and not set(used_ids) <= {item["id"] for item in profile["items"]}:
            raise AppError("使用的个人记忆已过期，请重新规划", 409)

    def checkpoint(
        self,
        user_id,
        task_id,
        token,
        *,
        checkpoints=None,
        status="running",
        result=None,
    ):
        row = self.task(user_id, task_id)
        if row["status"] != "running" or row["token"] != token:
            raise AppError("任务已取消或失效", 409)
        self.check_current(row)
        values = {
            "status": status,
            "updated_at": int(time.time()),
            "revision": tasks.c.revision + 1,
        }
        if checkpoints is not None:
            values["checkpoints"] = checkpoints
        if result is not None:
            values["result"] = result
        if status != "running":
            values.update(token=None, lease_until=0)
        with self.engine.begin() as connection:
            changed = connection.execute(
                update(tasks)
                .where(
                    tasks.c.id == task_id,
                    tasks.c.user_id == user_id,
                    tasks.c.token == token,
                    tasks.c.status == "running",
                    tasks.c.profile_revision
                    == select(profiles.c.revision)
                    .where(profiles.c.user_id == user_id)
                    .scalar_subquery(),
                    tasks.c.conversation_revision
                    == select(conversations.c.revision)
                    .where(
                        conversations.c.id == tasks.c.conversation_id,
                        conversations.c.user_id == user_id,
                    )
                    .scalar_subquery(),
                )
                .values(**values)
            )
            if changed.rowcount != 1:
                raise AppError("任务已取消或失效", 409)
        return self.task(user_id, task_id)

    def end_execution(self, user_id, task_id, token, *, status):
        """Release only this execution, even if its conversation has moved on.

        Unlike a content checkpoint, cleanup must work after scope invalidation.
        The token prevents cleanup from disturbing a newer execution. Stale
        derived data is discarded; current local steps remain resumable.
        """
        if status not in {"interrupted", "failed"}:
            raise ValueError("Unsupported execution terminal status")
        current_scope = (
            tasks.c.profile_revision
            == select(profiles.c.revision)
            .where(profiles.c.user_id == user_id)
            .scalar_subquery()
        ) & (
            tasks.c.conversation_revision
            == select(conversations.c.revision)
            .where(
                conversations.c.id == tasks.c.conversation_id,
                conversations.c.user_id == user_id,
            )
            .scalar_subquery()
        )
        with self.engine.begin() as connection:
            connection.execute(
                update(tasks)
                .where(
                    tasks.c.id == task_id,
                    tasks.c.user_id == user_id,
                    tasks.c.token == token,
                    tasks.c.status == "running",
                )
                .values(
                    status=case((current_scope, status), else_="invalidated"),
                    checkpoints=case(
                        (current_scope, tasks.c.checkpoints),
                        else_=literal({}, type_=JSON),
                    ),
                    result=None,
                    token=None,
                    lease_until=0,
                    revision=tasks.c.revision + 1,
                    updated_at=int(time.time()),
                )
            )

    def stop(self, user_id, task_id, expected_revision):
        row = self.task(user_id, task_id)
        if row["revision"] != expected_revision:
            raise AppError("任务已变化，请刷新后重试", 409)
        with self.engine.begin() as connection:
            changed = connection.execute(
                update(tasks)
                .where(
                    tasks.c.id == task_id,
                    tasks.c.user_id == user_id,
                    tasks.c.revision == expected_revision,
                )
                .values(
                    status="canceled",
                    token=None,
                    lease_until=0,
                    result=None,
                    checkpoints={},
                    revision=expected_revision + 1,
                    updated_at=int(time.time()),
                )
            )
            if changed.rowcount != 1:
                raise AppError("任务已变化，请刷新后重试", 409)
        return self.public(self.task(user_id, task_id))

    def complete(self, user_id, task_id, token, answer):
        """Task completion and conversation append are one transaction, never two writes."""
        row = self.task(user_id, task_id)
        self.check_current(row)
        with self.engine.begin() as connection:
            changed = connection.execute(
                update(tasks)
                .where(
                    tasks.c.id == task_id,
                    tasks.c.user_id == user_id,
                    tasks.c.token == token,
                    tasks.c.status == "running",
                    tasks.c.profile_revision
                    == select(profiles.c.revision)
                    .where(profiles.c.user_id == user_id)
                    .scalar_subquery(),
                )
                .values(
                    status="completed",
                    result=answer,
                    token=None,
                    lease_until=0,
                    revision=tasks.c.revision + 1,
                    updated_at=int(time.time()),
                )
            )
            if changed.rowcount != 1:
                raise AppError("任务已取消或失效", 409)
            updated = connection.execute(
                update(conversations)
                .where(
                    conversations.c.id == row["conversation_id"],
                    conversations.c.user_id == user_id,
                    conversations.c.revision == row["conversation_revision"],
                )
                .values(revision=conversations.c.revision + 1)
            )
            if updated.rowcount != 1:
                raise AppError("会话已更新，请重新规划", 409)
            connection.execute(
                insert(messages),
                [
                    {
                        "id": str(uuid4()),
                        "conversation_id": row["conversation_id"],
                        "sequence": row["conversation_revision"] * 2,
                        "role": "user",
                        "content": {"text": row["question"]},
                    },
                    {
                        "id": str(uuid4()),
                        "conversation_id": row["conversation_id"],
                        "sequence": row["conversation_revision"] * 2 + 1,
                        "role": "assistant",
                        "content": {
                            **answer,
                            "_uses_memory": bool(row["plan"].get("use_preferences")),
                            "_assistant_task_id": task_id,
                        },
                    },
                ],
            )
        return self.public(self.task(user_id, task_id))
