# ruff: noqa: B008 - FastAPI使用Depends和Query声明请求依赖与校验。
# 路由模块：个人记录与会话接口（全部需登录）。读写权限分层：只读走 current_user，写操作走 writable_user（+CSRF）。

from uuid import (
    UUID,  # 标准库：UUID 类型——路径参数与查询参数自动校验格式，非法 UUID 直接 422
)

from fastapi import (  # APIRouter 路由分组；Depends 依赖注入；Query 查询参数校验
    APIRouter,
    Depends,
    Query,
    Request,
)

from diabetes_platform.api.dependencies import get_services  # 取全局服务容器
from diabetes_platform.api.identity_dependencies import (  # 身份依赖（读）与写权限依赖（读+同源+CSRF）
    COOKIE_NAME,
    current_user,
    writable_user,
)
from diabetes_platform.api.streaming import answer_stream
from diabetes_platform.domain.personal.analysis_planning import plan_question
from diabetes_platform.schemas.personal import (  # 四个请求体的 Pydantic 契约
    ConversationRequest,
    ExtractRequest,
    SaveAssessmentRequest,
    TurnRequest,
)
from diabetes_platform.schemas.personal_analytics import PersonalAnalysisRequest

router = APIRouter(
    prefix="/api/me", tags=["个人记录与会话"]
)  # 统一前缀 /api/me；/docs 文档按"个人记录与会话"分组


@router.post("/assessments", status_code=201)  # 保存测评（写操作）：201 创建成功
async def save_assessment(
    body: SaveAssessmentRequest,
    user=Depends(writable_user),
    services=Depends(get_services),
):  # 契约=测评请求+存储授权 consent_to_store；写权限三重校验
    return await services.personal.assess(
        user["id"], body.features, body.question, model_consent=body.model_consent
    )  # 委托个人服务：跑测评 -> 按归属人落库 -> 追加 record_id/created_at


@router.get("/assessments")  # 测评历史（只读）：分页
def history(
    limit: int = Query(default=20, ge=1, le=50),  # 每页条数：1~50，防一次拉全表
    offset: int = Query(default=0, ge=0),  # 偏移量：非负
    user=Depends(current_user),  # 只需登录（读操作不做 CSRF）
    services=Depends(get_services),
):
    return {
        "items": services.store.history(user["id"], limit, offset)
    }  # 归属过滤查历史，包在 items 里返回


@router.get("/assessments/compare")  # 对比两次测评（只读）：left/right 为记录 id
def compare(
    left: UUID, right: UUID, user=Depends(current_user), services=Depends(get_services)
):  # 查询参数强制 UUID 格式
    return services.personal.compare(
        user["id"], str(left), str(right)
    )  # 委托个人服务：版本可比性判定+字段变化+分数差；str() 转回字符串传给存储层


@router.get("/assessments/{record_id}")  # 测评详情（只读）
def detail(
    record_id: UUID, user=Depends(current_user), services=Depends(get_services)
):  # 路径参数强制 UUID
    return services.store.assessment(
        user["id"], str(record_id)
    )  # 归属双条件查单条，查不到 404


@router.delete("/assessments/{record_id}")  # 删除单条测评（写操作）
def delete_assessment(
    record_id: UUID, user=Depends(writable_user), services=Depends(get_services)
):  # 写权限：身份+同源+CSRF
    services.store.delete_assessment(
        user["id"], str(record_id)
    )  # 归属过滤删除，影响行数不为 1 抛 404
    return {"deleted": True}  # 返回删除成功标志


@router.get("/conversations")  # 会话列表（只读）：分页
def conversations(
    limit: int = Query(default=20, ge=1, le=50),  # 每页 1~50 条
    offset: int = Query(default=0, ge=0),  # 偏移非负
    user=Depends(current_user),  # 登录即可
    services=Depends(get_services),
):
    return {
        "items": services.store.conversations(user["id"], limit, offset)
    }  # 本人全部会话分页


@router.post("/conversations", status_code=201)  # 新建会话（写操作）：201
def new_conversation(
    body: ConversationRequest,
    user=Depends(writable_user),
    services=Depends(get_services),
):  # 契约：标题默认"健康问答"、assessment_id 可选
    assessment_id = (
        str(body.assessment_id) if body.assessment_id else None
    )  # UUID 对象转字符串；None 保持 None（不关联测评）
    return services.store.new_conversation(
        user["id"], body.title, assessment_id
    )  # 落库（关联了测评会先做归属校验）


@router.get("/conversations/{conversation_id}/messages")  # 读会话消息（只读）：分页
def messages(
    conversation_id: UUID,  # 路径参数强制 UUID
    limit: int = Query(default=30, ge=1, le=100),  # 每页 1~100 条
    offset: int = Query(default=0, ge=0),  # 偏移非负
    user=Depends(current_user),  # 登录即可；store 内部还会先校验会话归属
    services=Depends(get_services),
):
    return {
        "items": services.store.conversation_messages(
            user["id"], str(conversation_id), limit, offset
        )
    }  # 先归属校验再按序号升序取消息


@router.post(
    "/conversations/{conversation_id}/messages"
)  # 会话内提问（写操作）：追加一轮问答
async def turn(
    conversation_id: UUID,
    body: TurnRequest,
    user=Depends(writable_user),
    services=Depends(get_services),
):  # 异步路由：内部要 await 大模型
    return await services.personal.turn(
        user["id"],
        str(conversation_id),
        body.question,
        model_consent=body.model_consent,
        concept_id=body.concept_id,
        use_web=body.use_web,
        use_preferences=body.use_preferences,
    )  # 委托个人服务：归属校验->拼有界历史->个性化问答->乐观锁落库


@router.delete("/conversations/{conversation_id}")  # 删除会话（写操作）
def delete_conversation(
    conversation_id: UUID, user=Depends(writable_user), services=Depends(get_services)
):  # 写权限三重校验
    services.store.delete_conversation(
        user["id"], str(conversation_id)
    )  # 归属过滤删除；消息经外键 CASCADE 连带删
    return {"deleted": True}  # 返回成功标志


@router.delete("/data")  # 清除本人隐私数据（写操作）：数据删除权（类 GDPR）
async def delete_data(
    request: Request, user=Depends(writable_user), services=Depends(get_services)
):  # 写权限：防他人恶意触发清除
    await services.personal_files.erase(
        user["id"], request.cookies[COOKIE_NAME], user["csrf"]
    )
    services.store.delete_private_data(
        user["id"]
    )  # 单事务删除该用户全部会话（连带消息）与测评
    return {
        "deleted": True,
        "notice": "本账号个人文件、测评与会话已删除；账号、访问审计和离线备份不在此操作范围内。",
    }  # 免责：删的是业务数据，账号本身与离线备份不承诺删除


@router.post("/extraction")  # 自由文本抽取问卷特征（写操作：要外发文本给模型）
async def extract(
    body: ExtractRequest, user=Depends(writable_user), services=Depends(get_services)
):  # 契约：文本 1~4000 字符 + consent_to_send 外发授权必须 True
    return await services.extraction.extract(
        body.text
    )  # 委托抽取服务：调网关 extract 任务 -> 领域校验 -> 返回候选特征（含 missing/conflicts/notice）


@router.post("/conversations/{conversation_id}/messages/stream")
async def stream_turn(
    conversation_id: UUID,
    body: TurnRequest,
    request: Request,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    conversation = services.store.conversation(user["id"], str(conversation_id))
    services.health.check_consent(
        body.model_consent,
        assessment=bool(conversation["assessment_id"]),
        history=bool(services.store.recent_messages(user["id"], str(conversation_id))),
    )  # Fail before opening SSE; the service repeats validation on actual context.
    return answer_stream(
        request,
        lambda emit: services.personal.turn(
            user["id"],
            str(conversation_id),
            body.question,
            model_consent=body.model_consent,
            concept_id=body.concept_id,
            use_web=body.use_web,
            use_preferences=body.use_preferences,
            callback=emit,
        ),
    )


@router.get("/analytics/catalog")
def personal_analytics_catalog(
    user=Depends(current_user), services=Depends(get_services)
):
    return services.personal_data_agent.catalog()


@router.post("/analytics/plan")
def personal_analytics_plan(body: PersonalAnalysisRequest, user=Depends(writable_user)):
    # Planning is local and does not touch records or a cloud model.
    if body.plan is not None:
        return {"status": "planned", "plan": body.plan.model_dump(mode="json")}
    return plan_question(body.question)


@router.post("/analytics/query")
async def personal_analytics_query(
    body: PersonalAnalysisRequest,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    # Identity can only come from the authenticated session, never from model text or JSON.
    return await services.personal_data_agent.run(user["id"], body)
