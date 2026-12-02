"""Typed YAML + live reflection -> relational metadata and a hashed publication.

This builder never lets a YAML SQL expression become executable application SQL.
Approved metric expressions and JOIN shapes remain in reviewed Python policy.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from omegaconf import OmegaConf
from sqlalchemy import (
    JSON,
    ForeignKey,
    MetaData,
    String,
    Table,
    delete,
    inspect,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.analytics.catalog import METRICS
from diabetes_platform.infrastructure.analytics.warehouse import DIMENSIONS, TABLE_NAMES


class MetaBase(DeclarativeBase):
    pass


class QueryTable(MetaBase):
    __tablename__ = "query_tables"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    definition: Mapped[dict] = mapped_column(JSON)


class QueryColumn(MetaBase):
    __tablename__ = "query_columns"
    id: Mapped[str] = mapped_column(String(140), primary_key=True)
    table_name: Mapped[str] = mapped_column(ForeignKey("query_tables.name"))
    definition: Mapped[dict] = mapped_column(JSON)


class QueryMetric(MetaBase):
    __tablename__ = "query_metrics"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    definition: Mapped[dict] = mapped_column(JSON)


class QueryMetricColumn(MetaBase):
    __tablename__ = "query_metric_columns"
    metric: Mapped[str] = mapped_column(
        ForeignKey("query_metrics.name"), primary_key=True
    )
    column: Mapped[str] = mapped_column(
        ForeignKey("query_columns.id"), primary_key=True
    )


class QueryPublication(MetaBase):
    __tablename__ = "query_publications"
    id: Mapped[str] = mapped_column(String(8), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    snapshot_sha: Mapped[str] = mapped_column(String(64))
    config_sha: Mapped[str] = mapped_column(String(64))
    catalog_sha: Mapped[str] = mapped_column(String(64))


@dataclass
class ColumnConfig:
    name: str = ""
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    sync: bool = False


@dataclass
class TableConfig:
    name: str = ""
    role: str = ""
    description: str = ""
    columns: list[ColumnConfig] = field(default_factory=list)


@dataclass
class MetricConfig:
    name: str = ""
    columns: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)


@dataclass
class MetaConfig:
    version: int = 1
    tables: list[TableConfig] = field(default_factory=list)
    metrics: list[MetricConfig] = field(default_factory=list)


DEFAULT_CONFIG = Path(__file__).resolve().parents[3] / "config/analytics_metadata.yaml"


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def load_meta_config(path=DEFAULT_CONFIG):
    try:
        config = OmegaConf.to_object(
            OmegaConf.merge(OmegaConf.structured(MetaConfig), OmegaConf.load(path))
        )
    except Exception:
        raise AppError("元数据YAML字段或类型不合法", 422) from None
    if (
        config.version != 1
        or {t.name for t in config.tables} != TABLE_NAMES
        or len(config.tables) != len(TABLE_NAMES)
    ):
        raise AppError("元数据配置只能包含已审核健康仓库表，且不能重复", 422)
    if {m.name for m in config.metrics} != set(METRICS) or len(config.metrics) != len(
        METRICS
    ):
        raise AppError("指标配置与已审核指标不一致", 422)
    return config


def build_meta(connection, snapshot_sha, path=DEFAULT_CONFIG):
    config = load_meta_config(path)
    inspector = inspect(connection)
    publication = {
        "tables": {},
        "columns": {},
        "metrics": {},
        "values": [],
        "relations": [],
        "grain": list(DIMENSIONS),
    }
    for item in config.tables:
        actual = inspector.get_columns(item.name)
        declared = {column.name: column for column in item.columns}
        if len(declared) != len(item.columns) or set(declared) != {
            c["name"] for c in actual
        }:
            raise AppError("配置字段与数据库实际列不一致，未发布元数据", 409)
        if item.role not in {"fact", "dimension"}:
            raise AppError("元数据表角色不合法", 422)
        primary = inspector.get_pk_constraint(item.name)["constrained_columns"]
        # Fact uniqueness is essential: joining screening and follow-up facts must
        # preserve cohort grain, including channel AND age_band.
        required_pk = set(DIMENSIONS) if item.role == "fact" else set(declared)
        if set(primary) != required_pk:
            raise AppError("仓库主键不满足已审核粒度，未发布元数据", 409)
        publication["tables"][item.name] = {
            "name": item.name,
            "role": item.role,
            "description": item.description,
            "primary_key": primary,
        }
        reflected = Table(item.name, MetaData(), autoload_with=connection)
        for column in actual:
            field_config = declared[column["name"]]
            key = item.name + "." + column["name"]
            examples = list(
                connection.execute(
                    select(reflected.c[column["name"]]).distinct().limit(100)
                ).scalars()
            )
            publication["columns"][key] = {
                "id": key,
                "name": column["name"],
                "table": item.name,
                "type": str(column["type"]),
                "description": field_config.description,
                "aliases": field_config.aliases,
                "primary_key": column["name"] in primary,
                "examples": examples[:10],
            }
            if field_config.sync:
                if (
                    column["name"] not in {"channel", "age_band"}
                    or item.role != "dimension"
                ):
                    raise AppError("只有已审核维度标签可以建立取值索引", 422)
                publication["values"] += [
                    {"field": column["name"], "value": str(v), "column": key}
                    for v in examples
                ]
        for foreign_key in inspector.get_foreign_keys(item.name):
            publication["relations"].append(
                {
                    "table": item.name,
                    "columns": foreign_key["constrained_columns"],
                    "target": foreign_key["referred_table"],
                    "target_columns": foreign_key["referred_columns"],
                }
            )
    dependencies = {
        "screenings": ["wh_screening.screenings"],
        "marked": ["wh_screening.marked"],
        "followups": ["wh_followup.followups"],
        "mark_rate": ["wh_screening.marked", "wh_screening.screenings"],
        "followup_rate": ["wh_followup.followups", "wh_screening.marked"],
    }
    for item in config.metrics:
        if set(item.columns) != set(dependencies[item.name]) or len(
            item.columns
        ) != len(dependencies[item.name]):
            raise AppError("指标字段依赖与已审核口径不一致", 422)
        publication["metrics"][item.name] = {
            **METRICS[item.name],
            "name": item.name,
            "columns": item.columns,
            "aliases": item.aliases,
        }
    for model in (
        QueryMetricColumn,
        QueryColumn,
        QueryMetric,
        QueryTable,
        QueryPublication,
    ):
        connection.execute(delete(model))
    for name, definition in publication["tables"].items():
        connection.execute(
            QueryTable.__table__.insert().values(name=name, definition=definition)
        )
    for name, definition in publication["columns"].items():
        connection.execute(
            QueryColumn.__table__.insert().values(
                id=name, table_name=definition["table"], definition=definition
            )
        )
    for name, definition in publication["metrics"].items():
        connection.execute(
            QueryMetric.__table__.insert().values(name=name, definition=definition)
        )
        for column in definition["columns"]:
            connection.execute(
                QueryMetricColumn.__table__.insert().values(metric=name, column=column)
            )
    config_sha = digest(OmegaConf.to_container(OmegaConf.structured(config)))
    sha = digest(publication)
    connection.execute(
        QueryPublication.__table__.insert().values(
            id="active",
            payload=publication,
            snapshot_sha=snapshot_sha,
            config_sha=config_sha,
            catalog_sha=sha,
        )
    )
    return {
        **publication,
        "sha256": sha,
        "snapshot_sha": snapshot_sha,
        "config_sha": config_sha,
    }


def verify_publication(payload, sha, snapshot_sha, current_snapshot):
    if digest(payload) != sha or current_snapshot != snapshot_sha:
        raise AppError("问数元数据发布记录与业务快照不一致，请重新构建", 409)
    if set(payload["tables"]) != TABLE_NAMES or set(payload["metrics"]) != set(METRICS):
        raise AppError("问数元数据包含未审核的表或指标", 409)
    return {**payload, "sha256": sha, "snapshot_sha": snapshot_sha}
