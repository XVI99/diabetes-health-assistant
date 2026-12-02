"""Owner identity and executable tool names never come from model output."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from diabetes_platform.schemas.model_consent import ModelConsent
from diabetes_platform.schemas.personal_analytics import PersonalAnalysisPlan

MemoryKind = Literal["exercise", "diet", "answer_style", "goal"]


class MemoryProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=500)


class MemoryWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: MemoryKind
    content: str = Field(min_length=2, max_length=240)
    consent_to_store: Literal[True]
    expected_revision: int = Field(ge=0)
    expires_in_days: int = Field(default=90, ge=1, le=365)

    @field_validator("content")
    @classmethod
    def meaningful(cls, value):
        if len(value.strip()) < 2:
            raise ValueError("请填写明确的偏好或目标")
        return value.strip()


class MemoryDelete(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=0)


class AssistantIntent(BaseModel):
    """LLM may choose intent, but cannot supply SQL, owner, dates or tool arguments."""

    model_config = ConfigDict(extra="forbid")
    analysis: bool = Field(strict=True)
    knowledge: bool = Field(strict=True)
    use_preferences: bool = Field(strict=True)
    needs_clarification: bool = Field(strict=True)


class AssistantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=500)
    conversation_id: UUID
    analysis_plan: PersonalAnalysisPlan | None = None
    use_preferences: bool = Field(default=False, strict=True)
    planner: Literal["local", "model"] = "local"
    model_consent: ModelConsent | None = None

    @field_validator("question")
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError("问题不能为空")
        return value.strip()


class AssistantExecution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    confirm_plan: Literal[True]
    model_consent: ModelConsent | None = None


class AssistantCancel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=0)
