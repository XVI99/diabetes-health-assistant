"""Persist tables, fields, metrics, and actual dimension values in SQL."""

from contextlib import nullcontext

from sqlalchemy import JSON, Column, Integer, String, Table, delete, insert, select

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.analytics.metadata_contract import (
    catalog_hash,
    default_catalog,
    validate_catalog,
)


def define_catalog_tables(metadata):
    tables = Table(
        "analytics_tables",
        metadata,
        Column("name", String(64), primary_key=True),
        Column("definition", JSON, nullable=False),
    )
    fields = Table(
        "analytics_fields",
        metadata,
        Column("name", String(64), primary_key=True),
        Column("table_name", String(64), nullable=False),
        Column("definition", JSON, nullable=False),
    )
    metrics = Table(
        "analytics_metrics",
        metadata,
        Column("name", String(64), primary_key=True),
        Column("table_name", String(64), nullable=False),
        Column("definition", JSON, nullable=False),
    )
    values = Table(
        "analytics_dimension_values",
        metadata,
        Column("id", String(64), primary_key=True),
        Column("field_name", String(64), nullable=False),
        Column("value", String(100), nullable=False),
        Column("aliases", JSON, nullable=False),
    )
    info = Table(
        "analytics_catalog_info",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("snapshot_sha", String(64), nullable=False),
        Column("sha256", String(64), nullable=False),
    )
    return tables, fields, metrics, values, info


def write_catalog(connection, tables, rows, snapshot_sha):
    table, fields, metrics, values, info = tables
    available = {
        name: sorted({row[name] for row in rows}) for name in ("channel", "age_band")
    }
    catalog = default_catalog(available)
    for target in (values, metrics, fields, table, info):
        connection.execute(delete(target))
    connection.execute(
        insert(table).values(name="health_daily", definition=catalog["table"])
    )
    connection.execute(
        insert(fields),
        [
            {"name": name, "table_name": "health_daily", "definition": definition}
            for name, definition in catalog["fields"].items()
        ],
    )
    connection.execute(
        insert(metrics),
        [
            {"name": name, "table_name": "health_daily", "definition": definition}
            for name, definition in catalog["metrics"].items()
        ],
    )
    if catalog["values"]:
        connection.execute(
            insert(values),
            [
                {
                    "id": catalog_hash(item),
                    "field_name": item["field"],
                    "value": item["value"],
                    "aliases": item["aliases"],
                }
                for item in catalog["values"]
            ],
        )
    connection.execute(
        insert(info).values(
            id=1, snapshot_sha=snapshot_sha, sha256=catalog_hash(catalog)
        )
    )


def read_catalog(engine, tables, snapshot_sha):
    table, fields, metrics, values, info = tables
    with (
        engine.connect() if hasattr(engine, "connect") else nullcontext(engine)
    ) as connection:
        manifest = (
            connection.execute(select(info).where(info.c.id == 1)).mappings().first()
        )
        if not manifest or manifest["snapshot_sha"] != snapshot_sha:
            raise AppError("元数据目录与业务快照不一致，请重新审核导入", 409)
        definition = connection.scalar(
            select(table.c.definition).where(table.c.name == "health_daily")
        )
        catalog = {
            "table": definition,
            "fields": {
                row.name: row.definition
                for row in connection.execute(select(fields).order_by(fields.c.name))
            },
            "metrics": {
                row.name: row.definition
                for row in connection.execute(select(metrics).order_by(metrics.c.name))
            },
            "values": [
                {"field": row.field_name, "value": row.value, "aliases": row.aliases}
                for row in connection.execute(
                    select(values).order_by(values.c.field_name, values.c.value)
                )
            ],
        }
    catalog["values"].sort(key=lambda row: (row["field"], row["value"]))
    if catalog_hash(catalog) != manifest["sha256"]:
        raise AppError("元数据目录哈希校验失败，未使用未经审核的修改", 409)
    return {
        **validate_catalog(catalog),
        "sha256": manifest["sha256"],
        "snapshot_sha": snapshot_sha,
        "origin": engine.dialect.name,
    }
