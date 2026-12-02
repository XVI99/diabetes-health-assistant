# 第7阶段实现；对应讲解见 doc/07 阶段教程。
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from diabetes_platform.schemas.analytics import AnalyticsQuery
from diabetes_platform.schemas.attribution import AttributionQuery


class QueryRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["query"]
    request: AnalyticsQuery


class AttributionRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["attribution"]
    request: AttributionQuery


RunRequest = Annotated[QueryRun | AttributionRun, Field(discriminator="kind")]
