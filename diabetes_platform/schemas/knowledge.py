# 第3阶段实现；对应讲解见 doc/03 阶段教程。
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class HyDEContent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    hypothesis: str = Field(min_length=1, max_length=800)


class QuestionRewrite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    rewritten_question: str = Field(min_length=1, max_length=1000)


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status_url: str | None = Field(default=None, min_length=1, max_length=1000)
    result_url: str | None = Field(default=None, min_length=1, max_length=1000)
    pdf_password: str | None = Field(default=None, max_length=256, repr=False)

    @model_validator(mode="after")
    def paired_urls(self):
        if bool(self.status_url) != bool(self.result_url):
            raise ValueError("远端状态及结果地址必须同时提供")
        return self


class BlockCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    block_id: str = Field(pattern=r"^p[0-9]+-(b[0-9]+|native-[0-9]+)$", max_length=60)
    text: str = Field(min_length=1, max_length=50000)


class ParseOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ocr_mode: Literal["auto", "txt", "ocr"] = "auto"
    ocr_pages: list[int] = Field(default_factory=list, max_length=200)
    corrections: list[BlockCorrection] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def validate_options(self):
        if any(type(page) is not int or page < 1 for page in self.ocr_pages) or len(
            set(self.ocr_pages)
        ) != len(self.ocr_pages):
            raise ValueError("OCR页码必须是无重复的正整数")
        if self.ocr_pages and self.corrections:
            raise ValueError("先完成OCR重识别，再基于新内容块进行人工修正")
        ids = [item.block_id for item in self.corrections]
        if len(set(ids)) != len(ids):
            raise ValueError("不能重复修正同一内容块")
        return self


class ReprocessRequest(ParseOptions):
    note: str = Field(min_length=1, max_length=1000)


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    trace_id: str = Field(min_length=36, max_length=36)
    category: Literal["unclear", "irrelevant", "inaccurate", "other"]
    comment: str = Field(default="", max_length=500)


class PublicationReview(BaseModel):
    """检查项由人确认；Pydantic不把字符串'yes'强行转换成True。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    source_checked: bool
    content_checked: bool
    assets_checked: bool
    retrieval_checked: bool
    warnings_acknowledged: bool
    note: str = Field(min_length=1, max_length=2000)
