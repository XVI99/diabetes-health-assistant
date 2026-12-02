"""Transactional task outbox and exclusive execution leases (SQLite, shared host)."""

import time
from uuid import uuid4

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    func,
    insert,
    select,
    update,
)

from diabetes_platform.core.errors import AppError

from .knowledge_tables import ingestion_tasks
from .models import metadata

LEASE_SECONDS = 1200  # Longer than the Linux prefork worker's 900s hard task limit.
REPUBLISH_SECONDS = 60


class DeliveryLeaseLost(AppError):
    """A stale execution must stop without overwriting or cleaning a new owner's data."""

    def __init__(self):
        super().__init__("导入执行权已过期或变更；旧执行者不能继续写入，请核对任务状态", 409)

ingestion_deliveries = Table(
    "knowledge_ingestion_deliveries",
    metadata,
    Column(
        "task_id",
        ForeignKey("ingestion_tasks.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("dispatch_after", Float, nullable=False, default=0),
    Column("lease_until", Float, nullable=False, default=0),
    Column("token", String(36)),
    Column("attempts", Integer, nullable=False, default=0),
)


class DeliveryRecords:
    def bind_delivery(self, task_id, token):
        """Bind one per-delivery repository; controller/local repositories stay unbound."""
        current = getattr(self, "_delivery_scope", None)
        if not token or (current is not None and current != (task_id, token)):
            raise DeliveryLeaseLost()
        self._delivery_scope = (task_id, token)

    def assert_delivery(self, connection=None, *, task_id=None, version_id=None):
        """Fence DB writes in their transaction using the current token and wall clock.

        The no-op conditional UPDATE obtains SQLite's writer lock. The lease check
        and subsequent write therefore cannot interleave with a takeover transaction.
        It does not extend the lease and cannot fence already-sent external requests.
        """
        scope = getattr(self, "_delivery_scope", None)
        if scope is None:
            return  # Compatibility with local execution and management repositories.
        bound_task, token = scope
        if task_id is not None and task_id != bound_task:
            raise DeliveryLeaseLost()
        if connection is None:
            with self.engine.begin() as writer:
                self.assert_delivery(writer, task_id=task_id, version_id=version_id)
            return
        result = connection.execute(
            update(ingestion_deliveries)
            .where(
                ingestion_deliveries.c.task_id == bound_task,
                ingestion_deliveries.c.token == token,
                # Compute at statement execution, including time spent waiting for a DB lock.
                ingestion_deliveries.c.lease_until > (func.julianday("now") - 2440587.5) * 86400.0,
            )
            .values(lease_until=ingestion_deliveries.c.lease_until)
        )
        if result.rowcount != 1:
            raise DeliveryLeaseLost()
        if version_id is not None:
            request = connection.scalar(select(ingestion_tasks.c.request).where(
                ingestion_tasks.c.id == bound_task,
            ))
            if not request or request.get("version_id") != version_id:
                raise DeliveryLeaseLost()

    def assert_controller(self):
        if getattr(self, "_delivery_scope", None) is not None:
            raise DeliveryLeaseLost()

    def delivery_candidates(self, limit=32, *, now=None):
        now = time.time() if now is None else now
        with self.engine.connect() as connection:
            return list(
                connection.scalars(
                    select(ingestion_deliveries.c.task_id)
                    .join(
                        ingestion_tasks,
                        ingestion_tasks.c.id == ingestion_deliveries.c.task_id,
                    )
                    .where(
                        ingestion_tasks.c.status == "queued",
                        ingestion_deliveries.c.dispatch_after <= now,
                        ingestion_deliveries.c.lease_until <= now,
                    )
                    .order_by(ingestion_deliveries.c.dispatch_after)
                    .limit(limit)
                )
            )

    def reserve_delivery(self, task_id, *, now=None):
        now = time.time() if now is None else now
        with self.engine.begin() as connection:
            result = connection.execute(
                update(ingestion_deliveries)
                .where(
                    ingestion_deliveries.c.task_id == task_id,
                    ingestion_deliveries.c.dispatch_after <= now,
                    ingestion_deliveries.c.lease_until <= now,
                    ingestion_deliveries.c.task_id.in_(
                        select(ingestion_tasks.c.id).where(
                            ingestion_tasks.c.status == "queued",
                        )
                    ),
                )
                .values(dispatch_after=now + REPUBLISH_SECONDS)
            )
            return result.rowcount == 1

    def acquire_delivery(self, task_id, *, now=None):
        now = time.time() if now is None else now
        token = str(uuid4())
        with self.engine.begin() as connection:
            acquired = connection.execute(
                update(ingestion_deliveries)
                .where(
                    ingestion_deliveries.c.task_id == task_id,
                    ingestion_deliveries.c.lease_until <= now,
                    ingestion_deliveries.c.task_id.in_(
                        select(ingestion_tasks.c.id).where(
                            ingestion_tasks.c.status == "queued",
                        )
                    ),
                )
                .values(
                    token=token,
                    lease_until=now + LEASE_SECONDS,
                    attempts=ingestion_deliveries.c.attempts + 1,
                )
            )
            if acquired.rowcount != 1:
                return None
            connection.execute(
                update(ingestion_tasks)
                .where(
                    ingestion_tasks.c.id == task_id,
                    ingestion_tasks.c.status == "queued",
                )
                .values(status="running", error=None)
            )
        return token

    def release_delivery(self, task_id, token):
        with self.engine.begin() as connection:
            connection.execute(
                update(ingestion_deliveries)
                .where(
                    ingestion_deliveries.c.task_id == task_id,
                    ingestion_deliveries.c.token == token,
                    # An expired running owner must remain discoverable by recovery.
                    ingestion_deliveries.c.lease_until > (func.julianday("now") - 2440587.5) * 86400.0,
                )
                .values(token=None, lease_until=0, dispatch_after=0)
            )

    def recover_expired_deliveries(self, *, now=None):
        """Never replay unknown remote submissions. Interrupted work needs explicit resume."""
        from .ingestion_records import ingestion_nodes

        now = time.time() if now is None else now
        with self.engine.begin() as connection:
            expired = select(ingestion_deliveries.c.task_id).where(
                ingestion_deliveries.c.token.is_not(None),
                ingestion_deliveries.c.lease_until <= now,
            )
            identifiers = list(connection.scalars(expired))
            if not identifiers:
                return 0
            connection.execute(
                update(ingestion_tasks)
                .where(
                    ingestion_tasks.c.id.in_(identifiers),
                    ingestion_tasks.c.status == "running",
                )
                .values(
                    status="interrupted",
                    error="Worker执行租约已过期；核对远端句柄后显式继续，禁止自动重发",
                )
            )
            connection.execute(
                update(ingestion_nodes)
                .where(
                    ingestion_nodes.c.task_id.in_(identifiers),
                    ingestion_nodes.c.status == "running",
                )
                .values(status="interrupted", error="Worker执行中断")
            )
            connection.execute(
                update(ingestion_deliveries)
                .where(
                    ingestion_deliveries.c.task_id.in_(identifiers),
                    ingestion_deliveries.c.lease_until <= now,
                )
                .values(token=None, lease_until=0, dispatch_after=0)
            )
        return len(identifiers)

    def initialize_outbox(self):
        # Upgrade existing queued tasks without modifying old task table columns.
        with self.engine.begin() as connection:
            pending = select(ingestion_tasks.c.id).where(
                ingestion_tasks.c.status.in_(["queued", "running"]),
                ~ingestion_tasks.c.id.in_(select(ingestion_deliveries.c.task_id)),
            )
            for task_id in connection.scalars(pending):
                connection.execute(
                    insert(ingestion_deliveries).values(
                        task_id=task_id,
                        dispatch_after=0,
                        lease_until=0,
                        attempts=0,
                    )
                )
                # An old in-process worker has no lease: require operator review.
                connection.execute(
                    update(ingestion_tasks)
                    .where(
                        ingestion_tasks.c.id == task_id,
                        ingestion_tasks.c.status == "running",
                    )
                    .values(
                        status="interrupted",
                        error="旧本地任务没有Worker租约，请核对后继续",
                    )
                )
            # Also handle tasks created by the new code in local mode before switching.
            connection.execute(
                update(ingestion_tasks)
                .where(
                    ingestion_tasks.c.status == "running",
                    ingestion_tasks.c.id.in_(
                        select(ingestion_deliveries.c.task_id).where(
                            ingestion_deliveries.c.token.is_(None),
                        )
                    ),
                )
                .values(
                    status="interrupted", error="旧本地任务没有Worker租约，请核对后继续"
                )
            )
