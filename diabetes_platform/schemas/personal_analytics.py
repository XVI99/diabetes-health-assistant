"""Plans contain health semantics, never executable SQL or a caller-supplied owner."""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

PersonalMetric = Literal[
    "score",
    "count",
    "HighBP",
    "HighChol",
    "BMI",
    "Smoker",
    "Stroke",
    "HeartDiseaseorAttack",
    "PhysActivity",
    "HvyAlcoholConsump",
    "NoDocbcCost",
    "GenHlth",
    "MentHlth",
    "PhysHlth",
    "DiffWalk",
    "Age",
    "Education",
    "Income",
]


class PersonalAnalysisPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["records", "trend", "summary", "compare"] = "summary"
    metric: PersonalMetric = "score"
    start: date
    end: date
    group_by: Literal["day", "week", "month"] = "day"
    baseline_start: date | None = None
    baseline_end: date | None = None
    record_ids: list[UUID] = Field(default_factory=list, max_length=2)
    explain: bool = Field(default=False, strict=True)
    limit: int = Field(default=20, ge=1, le=100, strict=True)
    offset: int = Field(default=0, ge=0, le=5000, strict=True)

    @model_validator(mode="after")
    def valid_ranges(self):
        if self.end < self.start or (self.end - self.start).days > 365:
            raise ValueError("查询范围须按时间顺序，单次最多366天")
        if (self.baseline_start is None) != (self.baseline_end is None):
            raise ValueError("请同时指定对照期的开始和结束日期")
        if self.baseline_start is not None:
            if (
                self.baseline_end < self.baseline_start
                or (self.baseline_end - self.baseline_start).days > 365
            ):
                raise ValueError("对照期须按时间顺序，最多366天")
            if self.baseline_end >= self.start:
                raise ValueError("对照期必须早于报告期，不能重叠")
        if self.record_ids and (
            self.action != "compare"
            or len(self.record_ids) != 2
            or len(set(self.record_ids)) != 2
        ):
            raise ValueError("记录对比必须选择两条不同的本人记录")
        if self.action != "compare" and (
            self.explain or self.baseline_start is not None
        ):
            raise ValueError("仅对比操作支持对照期或预测贡献分析")
        if self.record_ids and self.baseline_start is not None:
            raise ValueError("记录对比与时间段对比请选择一种")
        return self


class PersonalAnalysisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(default="", max_length=500)
    plan: PersonalAnalysisPlan | None = None

    @model_validator(mode="after")
    def supplied(self):
        self.question = self.question.strip()
        if not self.question and self.plan is None:
            raise ValueError("请填写问题或确认查询条件")
        return self
