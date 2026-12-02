"""Explicit consent applies to this submission, independently of storage consent."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelConsent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    accepted: bool
    notice_id: str = Field(min_length=64, max_length=64)
    scopes: list[Literal["question", "history", "assessment", "memory", "analysis"]] = Field(max_length=5)
