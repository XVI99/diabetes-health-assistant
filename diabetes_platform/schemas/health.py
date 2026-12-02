"""Validate external input and the shape of model-generated content."""
# 模块说明：用 Pydantic 模型校验两类数据——
# 1. 外部用户提交的请求（AssessmentRequest / QuestionRequest）
# 2. LLM 生成内容的结构约束（AdviceContent / AnswerContent）

from pydantic import (  # Pydantic v2：数据模型与字段校验工具
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from diabetes_platform.domain.health.concepts import BY_ID
from diabetes_platform.domain.health.features import (
    validate_features,  # 复用领域层的16项特征校验规则
)
from diabetes_platform.schemas.model_consent import ModelConsent


class PredictionRequest(BaseModel):  # 仅预测请求；测评与建议接口继承同一份校验
    model_config = ConfigDict(
        extra="forbid", strict=True
    )  # forbid：拒绝未声明字段；strict：类型必须严格匹配（不做隐式转换，如 "1" 不会转成 1）
    features: dict[
        str, int | float
    ]  # 16项问卷特征，键为字符串、值为数字；具体内容由下方校验器把关
    confirmed: bool  # 用户是否已核对并确认问卷信息

    # field_validator 讲解：
    # 类型注解 features: dict[str, int | float] 只是"入门检查"，只能保证传进来的是字典、值是数字；
    # 但管不了更深的要求，比如：必须恰好16个字段（不能多不能少）、每个值在合法范围内（如 BMI 1~100）、
    # 整数字段不能填 1.5。这些规则写在 features.py 的 validate_features 里。
    # @field_validator("features") 的作用就是"挂接"：告诉 Pydantic 校验该字段时，除了类型检查，
    # 还要额外调用下面这个函数。执行时机：客户端提交 JSON -> Pydantic 解析 -> 基础类型检查 ->
    # 自动调用 check_features -> 校验失败抛 ValueError（API 返回 422），成功则用其返回值作为最终字段值。
    # @classmethod 是 Pydantic v2 对校验器的固定写法要求；value 参数就是用户提交的 features 内容。
    @field_validator("features")  # 声明：下面这个函数负责额外校验 features 字段
    @classmethod  # Pydantic v2 要求校验器为类方法
    def check_features(
        cls, value
    ):  # 委托领域层的 validate_features 做字段集合/范围/类型校验
        return validate_features(value)

    @field_validator(
        "confirmed"
    )  # 同理：校验 confirmed 字段时额外执行下面的函数（这里未复用领域层，规则简单就地写）
    @classmethod  # 类方法形式
    def check_confirmation(
        cls, value
    ):  # 必须显式为 True，防止把 1/"true" 等隐式当作确认
        if value is not True:
            raise ValueError("请先核对并确认问卷")
        return value


class AssessmentRequest(PredictionRequest):  # 健康评估：预测之后继续检索及生成建议
    model_consent: ModelConsent | None = None
    question: str = Field(
        default="", max_length=500
    )  # 可选的追问，默认空串，最长500字符


class QuestionRequest(BaseModel):  # 自由提问请求体：向 LLM 咨询健康问题
    model_config = ConfigDict(
        extra="forbid", strict=True
    )  # 同上：拒绝多余字段，严格类型匹配
    question: str = Field(min_length=1, max_length=500)  # 问题文本：必填，1~500字符
    features: dict[str, int | float] | None = (
        None  # 可选的问卷特征：提供时用于个性化回答，None 表示不携带
    )
    concept_id: str | None = Field(default=None, min_length=1, max_length=80)
    use_web: bool = False
    model_consent: ModelConsent | None = None

    @field_validator("concept_id")
    @classmethod
    def known_concept(cls, value):
        if value is not None and value not in BY_ID:
            raise ValueError("请选择目录中的健康概念")
        return value

    @field_validator("question")  # 针对 question 文本的清洗
    @classmethod  # 类方法形式
    def check_question(cls, value):  # 先去掉首尾空白
        value = value.strip()
        if not value:  # 去掉空白后为空说明全是空格，拒绝
            raise ValueError("问题不能全是空格")
        return value  # 返回清洗后的问题文本

    @field_validator("features")  # 针对 features 的校验器
    @classmethod  # 类方法形式
    def check_features(cls, value):  # features 允许为 None（不携带）
        if value is None:
            return None
        return validate_features(value)  # 非 None 时同样委托领域层做完整校验


class AdviceContent(
    BaseModel
):  # LLM 生成的"健康建议"结构契约：约束模型输出必须长成这个形状
    model_config = ConfigDict(
        extra="forbid", strict=True
    )  # 模型多输出的字段一律拒绝，防止内容跑偏
    summary: str = Field(
        min_length=1, max_length=1500
    )  # 总体建议摘要：必填，最长1500字符
    recommendations: list[str] = Field(
        min_length=1, max_length=6
    )  # 具体建议列表：至少1条，最多6条
    follow_up: list[str] = Field(
        min_length=1, max_length=4
    )  # 后续随访/复查事项：至少1条，最多4条
    citations: list[str] = Field(
        min_length=1, max_length=4
    )  # 引用来源列表：至少1条，最多4条（保证建议有据可依）


class AnswerContent(BaseModel):  # LLM 生成的"问答回复"结构契约
    model_config = ConfigDict(
        extra="forbid", strict=True
    )  # 同上：严格结构，多余字段拒绝
    answer: str = Field(min_length=1, max_length=3000)  # 回答正文：必填，最长3000字符
    citations: list[str] = Field(
        min_length=1, max_length=4
    )  # 引用来源列表：至少1条，最多4条
