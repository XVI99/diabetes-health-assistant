# 第4阶段实现；对应讲解见 doc/04 阶段教程。
"""Strict constrained NL2SQL policy: execute only the confirmed query shape."""

import sqlglot
from sqlglot import exp

from diabetes_platform.core.errors import AppError


def validate_sql(candidate, expected):
    try:
        trees = sqlglot.parse(candidate, read="mysql")
        if len(trees) != 1 or not isinstance(trees[0], exp.Select):
            raise ValueError("one_select_required")
        actual = trees[0].sql(dialect="mysql", normalize=True, comments=False)
        approved = sqlglot.parse_one(expected, read="mysql").sql(dialect="mysql", normalize=True, comments=False)
        if actual != approved:
            raise ValueError("confirmed_shape_mismatch")
        # Execute the canonical approved SQL, never the raw model string.
        return approved
    except (sqlglot.errors.ParseError, ValueError) as error:
        raise AppError("SQL与已确认指标、字段、日期及只读查询结构不一致", 422) from error
