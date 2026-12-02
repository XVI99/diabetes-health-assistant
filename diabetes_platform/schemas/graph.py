# 第6阶段实现；对应讲解见 doc/06 阶段教程。
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["disease", "symptom", "risk_factor", "test", "complication", "medication", "concept"]

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("实体名不能为空或含控制字符")
        return value


class GraphStatement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: Entity
    predicate: Literal[
        "associated_with",
        "has_symptom",
        "assessed_by",
        "complication_information",
        "medication_information",
        "related_information",
    ]
    object: Entity
    chunk_id: UUID
    quote: str = Field(min_length=8, max_length=500)


class GraphCandidate(GraphStatement):
    version_id: UUID


class GraphExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidates: list[GraphStatement] = Field(max_length=6)


class ExtractGraphRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: UUID
    consent_to_send: Literal[True]


class GraphSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=200)
