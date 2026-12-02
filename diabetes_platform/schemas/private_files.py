from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FileGrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    recipient_username: str = Field(
        min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_]+$"
    )
    expires_in_minutes: int = Field(default=10, ge=1, le=10080)
    purpose: Literal["view"] = "view"
    consent: Literal[True]

    @field_validator("consent", mode="before")
    @classmethod
    def explicit_consent(cls, value):
        if value is not True:
            raise ValueError("须明确同意授权")
        return value


class PrivateParseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    consent: Literal[True]
    expires_in_minutes: int = Field(default=10, ge=1, le=60)
    pdf_password: str | None = Field(default=None, max_length=256, repr=False)
    ocr_mode: Literal["auto", "txt", "ocr"] = "auto"
    ocr_pages: list[int] = Field(default_factory=list, max_length=200)

    @field_validator("consent", mode="before")
    @classmethod
    def consent_true(cls, value):
        return FileGrantRequest.explicit_consent(value)

    @field_validator("ocr_pages")
    @classmethod
    def positive_pages(cls, value):
        if any(n < 1 for n in value) or len(value) != len(set(value)):
            raise ValueError("OCR页码须为不重复正整数")
        return value
