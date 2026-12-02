"""Writable judgments and explicit, source-bound AI review submission."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ReviewEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    case_id: str = Field(min_length=1, max_length=80)
    variant: Literal["baseline", "guarded"]
    result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    checks: dict[str, bool | None] = Field(min_length=1, max_length=20)
    notes: str = Field(default="", max_length=4000)


class ReviewVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=0, le=2_147_483_646)
    results_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class ReviewDraft(ReviewVersion):
    reviews: list[ReviewEntry] = Field(min_length=1, max_length=200)


class AIReviewSubmission(ReviewVersion):
    ai_review_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
