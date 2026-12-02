# 第4阶段实现；对应讲解见 doc/04 阶段教程。
"""Confirmed business query contracts, separate from personal questionnaire data."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Metric = Literal["screenings", "marked", "followups", "mark_rate", "followup_rate"]
Dimension = Literal["none", "day", "channel", "age_band"]
MetadataMethod = Literal[
    "hybrid",
    "sql_exact",
    "bm25",
    "elasticsearch",
    "bge_m3",
    "tei_base",
    "tei_large",
    "api",
]


class AnalyticsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=500)
    start: date
    end: date
    metric: Metric
    group_by: Dimension = "none"
    channel: str | None = Field(default=None, min_length=1, max_length=40)
    age_band: str | None = Field(default=None, min_length=1, max_length=40)
    order: Literal["label", "value_desc"] = "label"
    metadata_method: MetadataMethod = "hybrid"
    align_dimensions: bool = True
    layout: Literal["aggregate", "warehouse"] = "aggregate"
    enhance_retrieval: bool = False

    @model_validator(mode="after")
    def check_period(self):
        if self.end < self.start or (self.end - self.start).days > 92:
            raise ValueError("日期应从早到晚，单次范围最多93天")
        return self


class SQLContent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sql: str = Field(min_length=1, max_length=4000)


class CompareQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline: AnalyticsQuery
    report: AnalyticsQuery

    @model_validator(mode="after")
    def same_definition(self):
        for name in (
            "metric",
            "group_by",
            "channel",
            "age_band",
            "order",
            "metadata_method",
            "align_dimensions",
            "layout",
            "enhance_retrieval",
        ):
            if getattr(self.baseline, name) != getattr(self.report, name):
                raise ValueError("两期指标、维度、筛选与排序必须一致")
        if self.baseline.end >= self.report.start:
            raise ValueError("基期与报告期须依次排列且不重叠")
        return self


class MetadataSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=500)
    method: MetadataMethod = "hybrid"


class QueryIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: Metric | None = None
    start: date | None = None
    end: date | None = None
    group_by: Dimension = "none"
    channel: str | None = Field(default=None, max_length=40)
    age_band: str | None = Field(default=None, max_length=40)
    order: Literal["label", "value_desc"] = "label"
    ambiguities: list[str] = Field(default_factory=list, max_length=8)


class NaturalQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=500)
    reference_date: date | None = None
    metadata_method: MetadataMethod = "hybrid"


class KeywordExpansion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[str] = Field(max_length=3)
    metrics: list[str] = Field(max_length=3)
    values: list[str] = Field(max_length=3)


class SchemaSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tables: list[str] = Field(max_length=6)
    metrics: list[str] = Field(max_length=5)
    columns: list[str] = Field(default_factory=list, max_length=30)
