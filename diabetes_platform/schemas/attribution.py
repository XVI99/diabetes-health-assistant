# 第5阶段实现；对应讲解见 doc/05 阶段教程。
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from diabetes_platform.schemas.analytics import AnalyticsQuery, CompareQuery


class AttributionQuery(CompareQuery):
    strategy: Literal["auto", "additive", "ratio", "product"] = "auto"
    dimension: Literal["channel", "age_band"] = "channel"
    top_k: int = Field(default=6, ge=1, le=10)

    @model_validator(mode="after")
    def equal_duration(self):
        if self.baseline.end - self.baseline.start != self.report.end - self.report.start:
            raise ValueError("本章归因要求两期日历长度相同，期间总量才便于核对")
        return self


class OverviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date
    end: date
    channel: str | None = Field(default=None, min_length=1, max_length=40)
    age_band: str | None = Field(default=None, min_length=1, max_length=40)

    @model_validator(mode="after")
    def period(self):
        self.plan("screenings", "none")
        return self

    def plan(self, metric, group):
        return AnalyticsQuery.model_validate(
            {
                "question": "按已确认筛选读取统计总览组件",
                "start": self.start,
                "end": self.end,
                "metric": metric,
                "group_by": group,
                "channel": self.channel,
                "age_band": self.age_band,
            }
        )
