"""A narrow read repository. Owner and date predicates are built by trusted code."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import sqlglot
from sqlalchemy import Index, func, select
from sqlalchemy.dialects import sqlite

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.database.models import assessments

MAX_RECORDS = 5000


def utc_bounds(start, end):
    zone = ZoneInfo("Asia/Shanghai")
    lower = datetime.combine(start, time.min, zone).astimezone(UTC)
    upper = datetime.combine(end + timedelta(days=1), time.min, zone).astimezone(UTC)
    return lower.isoformat(), upper.isoformat()


def validate_personal_sql(sql, expected):
    """The complete AST must match the server-owned, parameterized read statement."""
    try:
        statements = sqlglot.parse(sql, read="sqlite")
        reference = sqlglot.parse_one(expected, read="sqlite")
        if len(statements) != 1 or statements[0] != reference:
            raise ValueError("unexpected SQL")
        if not isinstance(reference, sqlglot.exp.Select):
            raise TypeError("not a read")
        if {table.name for table in reference.find_all(sqlglot.exp.Table)} != {
            "assessments"
        }:
            raise ValueError("unexpected table")
        owner = any(
            isinstance(item.left, sqlglot.exp.Column) and item.left.name == "user_id"
            for item in reference.find_all(sqlglot.exp.EQ)
        )
        if not owner:
            raise ValueError("owner predicate missing")
    except Exception as error:
        raise AppError("个人查询未通过只读与归属结构校验", 403) from error


class PersonalAnalyticsRepository:
    def __init__(self, engine):
        self.engine = engine
        # Shared metadata may already contain this index in another application instance.
        index = next(
            (
                item
                for item in assessments.indexes
                if item.name == "ix_assessments_owner_created"
            ),
            None,
        )
        if index is None:
            index = Index(
                "ix_assessments_owner_created",
                assessments.c.user_id,
                assessments.c.created_at,
            )
        index.create(engine, checkfirst=True)

    def load(self, user_id, plan):
        periods = [("report", plan.start, plan.end)]
        if plan.baseline_start is not None:
            periods.append(("baseline", plan.baseline_start, plan.baseline_end))
        results, templates = {}, []
        with self.engine.connect() as connection:
            # Explicit SQLite read transaction gives both periods/counts one snapshot.
            connection.exec_driver_sql("BEGIN")
            for label, start, end in periods:
                lower, upper = utc_bounds(start, end)
                predicates = [
                    assessments.c.user_id == user_id,
                    assessments.c.created_at >= lower,
                    assessments.c.created_at < upper,
                ]
                if plan.record_ids:
                    predicates.append(
                        assessments.c.id.in_([str(value) for value in plan.record_ids])
                    )
                count = connection.execute(
                    select(func.count()).select_from(assessments).where(*predicates)
                ).scalar_one()
                if count > MAX_RECORDS:
                    raise AppError(
                        "所选时间段超过5000条记录，请缩小范围；不会截取部分记录计算统计",
                        413,
                    )
                statement = (
                    select(
                        assessments.c.id,
                        assessments.c.created_at,
                        assessments.c.result["prediction"].label("prediction"),
                    )
                    .where(*predicates)
                    .order_by(assessments.c.created_at, assessments.c.id)
                    .limit(MAX_RECORDS)
                )
                sql = str(
                    statement.compile(
                        dialect=sqlite.dialect(),
                        compile_kwargs={"render_postcompile": True},
                    )
                )
                validate_personal_sql(sql, sql)
                rows = [dict(row) for row in connection.execute(statement).mappings()]
                if plan.record_ids and {row["id"] for row in rows} != {
                    str(value) for value in plan.record_ids
                }:
                    raise AppError(
                        "所选测评不存在、不属于本人或不在查询日期范围内", 404
                    )
                results[label] = rows
                templates.append(sql)
            connection.rollback()
        return {"periods": results, "sql_templates": templates}
