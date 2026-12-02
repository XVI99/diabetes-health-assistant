from uuid import (
    UUID,  # 标准库：UUID 类型——用于 assessment_id 的格式校验（Pydantic 自动解析并验证）
)

from pydantic import (  # Pydantic v2：数据模型、严格配置、字段约束、自定义校验器
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from diabetes_platform.domain.health.concepts import BY_ID
from diabetes_platform.schemas.model_consent import ModelConsent

from .health import (
    AssessmentRequest,  # 复用测评请求契约：SaveAssessmentRequest 直接继承它
)


class Credentials(BaseModel):  # 注册/登录凭据请求体
    model_config = ConfigDict(
        extra="forbid", strict=True
    )  # 拒绝未声明字段；类型严格匹配不隐式转换
    username: str = Field(
        pattern=r"^[a-zA-Z0-9_]{3,32}$"
    )  # 用户名：3~32 位，只允许字母/数字/下划线（正则白名单，防怪异输入）
    password: str = Field(
        min_length=12, max_length=128
    )  # 密码：最少 12 位强制高熵弱化弱密码；最长 128 防 DoS 式超长输入


class ProfileUpdate(BaseModel):  # 修改昵称请求体
    model_config = ConfigDict(
        extra="forbid", strict=True
    )  # 同上：多余字段拒绝、严格类型
    display_name: str = Field(
        min_length=1, max_length=60
    )  # 昵称：1~60 字符（与 users 表的列宽一致）


class SaveAssessmentRequest(
    AssessmentRequest
):  # 保存测评请求：继承测评请求（16特征+confirmed+question）再加存储授权
    consent_to_store: bool  # 是否同意把问卷与测评结果存进数据库（隐私授权开关）

    @field_validator("consent_to_store")  # 针对 consent_to_store 的校验器
    @classmethod  # Pydantic v2 类方法要求
    def check_consent(cls, value):  # 必须显式为 True 才放行
        if (
            value is not True
        ):  # 严格 is not True：1/"true" 等（strict 模式下本就进不来）一律拒绝
            raise ValueError("保存前请明确确认存储问卷与测评结果")  # 未授权不允许落库
        return value


class ConversationRequest(BaseModel):  # 新建会话请求体
    model_config = ConfigDict(
        extra="forbid"
    )  # 拒绝多余字段；注意没开 strict：assessment_id 允许 Pydantic 自动把字符串解析为 UUID
    title: str = Field(
        default="健康问答", min_length=1, max_length=80
    )  # 会话标题：默认"健康问答"，1~80 字符（对齐 conversations 表列宽）
    assessment_id: UUID | None = (
        None  # 可选关联测评 id：传了则校验 UUID 格式，None 表示不关联
    )


class TurnRequest(BaseModel):  # 会话内提问请求体（追加一轮问答）
    model_config = ConfigDict(extra="forbid", strict=True)  # 多余字段拒绝、严格类型
    question: str = Field(min_length=1, max_length=500)  # 问题：1~500 字符
    concept_id: str | None = Field(default=None, min_length=1, max_length=80)
    use_web: bool = False
    use_preferences: bool = False
    model_consent: ModelConsent | None = None

    @field_validator("concept_id")
    @classmethod
    def known_concept(cls, value):
        if value is not None and value not in BY_ID:
            raise ValueError("请选择目录中的健康概念")
        return value

    @field_validator("question")  # 针对 question 的清洗校验
    @classmethod  # 类方法
    def nonblank(cls, value):  # 拒绝纯空格
        if not value.strip():  # 去空白后为空
            raise ValueError("问题不能只包含空格")  # 报错
        return value.strip()  # 返回去掉首尾空白的问题文本


class ExtractRequest(BaseModel):  # 从自由文本抽取问卷特征的请求体（发给大模型解析）
    model_config = ConfigDict(extra="forbid", strict=True)  # 多余字段拒绝、严格类型
    text: str = Field(min_length=1, max_length=4000)  # 待解析文本：1~4000 字符，防超长
    consent_to_send: bool  # 是否同意把这段文本发送给外部模型服务（数据外发授权）

    @field_validator("consent_to_send")  # 针对 consent_to_send 的校验器
    @classmethod  # 类方法
    def check_consent(cls, value):  # 必须显式 True 才允许外发
        if value is not True:  # 严格判定
            raise ValueError("请确认将描述发送到模型服务")  # 未授权不外发
        return value


class ExtractionContent(
    BaseModel
):  # 大模型"特征抽取"输出的结构契约：约束模型返回的 JSON 形状
    model_config = ConfigDict(
        extra="forbid", strict=True
    )  # 多余字段一律拒绝，防内容跑偏
    features: dict[
        str, int | float | None
    ]  # 抽到的特征值：键为字段名，值为数字或 None（None 表示"文中没提到"）
    conflicts: list[str] = Field(
        max_length=16
    )  # 矛盾描述列表（如文中前后体重不一致）：至多 16 条，超出说明文本异常
