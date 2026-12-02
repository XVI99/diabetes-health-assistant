"""Per-administrator drafts with compare-and-swap and immutable submission."""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Column,
    ForeignKey,
    Integer,
    String,
    Table,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.models import metadata

behavior_reviews = Table(
    "behavior_reviews",
    metadata,
    Column("run_id", String(80), primary_key=True),
    Column("reviewer_id", ForeignKey("users.id"), primary_key=True),
    Column("results_sha256", String(64), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("reviews", JSON, nullable=False),
    Column("updated_at", String(40), nullable=False),
    Column("submitted_at", String(40)),
)


class EvaluationRepository:
    def __init__(self, engine):
        self.engine = engine

    def get(self, run_id, reviewer_id):
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(behavior_reviews).where(
                        behavior_reviews.c.run_id == run_id,
                        behavior_reviews.c.reviewer_id == reviewer_id,
                    )
                )
                .mappings()
                .first()
            )
        return dict(row) if row else None

    def save(
        self, run_id, reviewer_id, results_sha256, revision, reviews, *, submit=False
    ):
        now = datetime.now(UTC).isoformat()
        values = {
            "results_sha256": results_sha256,
            "revision": revision + 1,
            "status": "submitted" if submit else "draft",
            "reviews": reviews,
            "updated_at": now,
            "submitted_at": now if submit else None,
        }
        try:
            with self.engine.begin() as connection:
                if revision == 0:
                    connection.execute(
                        insert(behavior_reviews).values(
                            run_id=run_id, reviewer_id=reviewer_id, **values
                        )
                    )
                else:
                    changed = connection.execute(
                        update(behavior_reviews)
                        .where(
                            behavior_reviews.c.run_id == run_id,
                            behavior_reviews.c.reviewer_id == reviewer_id,
                            behavior_reviews.c.revision == revision,
                            behavior_reviews.c.results_sha256 == results_sha256,
                            behavior_reviews.c.status == "draft",
                        )
                        .values(**values)
                    )
                    if changed.rowcount != 1:
                        raise AppError("评分已更新或已提交，请重新载入后查看", 409)
        except IntegrityError as error:
            raise AppError("评分已更新，请重新载入后查看", 409) from error
        # Return the committed version, not a later concurrent writer's state.
        return {"run_id": run_id, "reviewer_id": reviewer_id, **values}
