# ruff: noqa: B008 - FastAPI使用Depends和Query声明请求依赖与校验。
# 路由模块：健康业务相关 HTTP 接口。请求校验交给 Pydantic 模型，业务编排交给领域服务，路由层只做转发。

import asyncio

from fastapi import (  # APIRouter：路由分组注册；Depends：依赖注入（每个请求经过 get_services 拿到服务容器）
    APIRouter,
    Depends,
    Request,
)

from diabetes_platform.api.dependencies import (
    get_services,  # 依赖函数：从 request.app.state 取全局共享的 Services 实例
)
from diabetes_platform.api.streaming import answer_stream
from diabetes_platform.domain.health.features import (
    describe_features,
    fields_for_form,  # 生成问卷表单字段描述（名称/标签/范围/选项）
)
from diabetes_platform.schemas.health import (  # 两个请求体的 Pydantic 契约（含严格校验）
    AssessmentRequest,
    PredictionRequest,
    QuestionRequest,
)

router = APIRouter()  # 创建路由器：由 main.py 挂载进应用


@router.get("/health", tags=["Health"])  # 存活探针：给运维/负载均衡检查服务是否在线
def health():  # 无业务逻辑，直接回固定内容
    return {"status": "ok", "framework": "FastAPI"}  # 服务在线标志 + 框架标识


@router.get("/api/status")  # 状态接口：报告 LLM 模式与预测器是否就绪
def status(
    services=Depends(get_services),
):  # Depends 注入服务容器：FastAPI 每次请求自动解析该依赖
    return {
        "llm_mode": services.settings.mode,
        "predictor_ready": services.predictor.model is not None,
    }  # 模式（demo/live）+ 模型加载是否成功


@router.get("/api/assessment/schema")  # 问卷 schema 接口：前端拉取表单字段定义用
def schema():  # 静态数据，无需服务依赖
    return {
        "fields": fields_for_form()
    }  # 16 项字段的完整描述（含选项文案），前端据此动态渲染表单


@router.post("/api/prediction")
async def prediction(body: PredictionRequest, services=Depends(get_services)):
    """Return the real classifier result without retrieval or a model-provider call."""
    result = await asyncio.to_thread(services.predictor.predict, body.features)
    return {
        "prediction": result,
        "questionnaire": describe_features(result["features"]),
    }


@router.post(
    "/api/assessment"
)  # 测评接口：提交问卷特征（+可选追问）做风险预测并生成健康建议
async def assessment(
    body: AssessmentRequest, services=Depends(get_services)
):  # body 由 Pydantic 校验（16字段/确认标记/长度限制）；services 注入容器
    return await services.health.assess(
        body.features, body.question, model_consent=body.model_consent
    )  # 委托领域服务：预测 -> 检索 -> 生成建议 -> 组装返回（含降级分支）


@router.post("/api/qa")  # 问答接口：自由提问，可选携带问卷特征获得个性化回答
async def question_answer(
    body: QuestionRequest, services=Depends(get_services)
):  # body 校验：问题非空去空白、特征可选且须合规
    return await services.health.answer(
        body.question,
        body.features,
        model_consent=body.model_consent,
        concept_id=body.concept_id,
        use_web=body.use_web,
    )  # 委托领域服务：检索证据 -> demo 摘录/live 生成/证据不足分流


@router.post("/api/qa/stream")
async def stream_answer(
    body: QuestionRequest, request: Request, services=Depends(get_services)
):
    services.health.check_consent(
        body.model_consent, assessment=body.features is not None
    )
    return answer_stream(
        request,
        lambda emit: services.health.answer(
            body.question,
            body.features,
            model_consent=body.model_consent,
            concept_id=body.concept_id,
            use_web=body.use_web,
            callback=emit,
        ),
    )


@router.get("/api/qa/disclosure")
def model_disclosure(services=Depends(get_services)):
    return services.health.model_disclosure()
