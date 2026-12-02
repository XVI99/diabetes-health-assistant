"""Coordinate prediction, evidence retrieval and health education."""

# 模块说明：领域服务层——编排三件事：ML 风险预测、知识库证据检索、LLM 健康教育生成。
import asyncio  # 标准库：asyncio.to_thread 把同步阻塞调用丢进线程池，避免卡住事件循环

from diabetes_platform.core.errors import (  # 项目自定义异常：模型不可用
    AppError,
    ModelUnavailable,
)
from diabetes_platform.domain.health.features import (
    describe_features,  # 把特征数值翻译成中文含义列表
)
from diabetes_platform.domain.health.model_consent import (
    disclosure,
    permitted,
    validate_consent,
)


def evidence_for(
    content, sources
):  # 按 LLM 输出的 citations 过滤证据，只返回被引用的条目（含可跳转 url）
    result = []  # 收集被引用的证据
    for source in sources:  # 遍历本次检索到的全部证据
        if (
            source["id"] in content["citations"]
        ):  # 只保留模型在 citations 中声明引用过的 id
            result.append(
                {
                    key: source[key]
                    for key in (
                        "id",
                        "title",
                        "url",
                        "source_type",
                        "review_status",
                        "retrieved_at",
                    )
                    if key in source
                }
            )  # 只暴露来源信息，不带正文
    return result  # 返回被引用证据列表，供前端展示"回答依据"


class HealthService:  # 健康领域服务：组合 predictor（预测器）、knowledge（知识检索）、gateway（LLM 网关）
    def __init__(
        self, predictor, knowledge, gateway, mode, trace_store=None, settings=None
    ):  # 依赖注入：四个组件由上层组装好后传入
        self.predictor = predictor  # ML 风险预测器（Predictor 实例）
        self.knowledge = knowledge  # 本地知识库检索器（LocalKnowledge 实例）
        self.gateway = gateway  # 大模型调用网关（LLMGateway 实例）
        self.mode = mode  # 当前 LLM 工作模式（"demo" 或 "live"），决定是否真实调用模型
        self.trace_store = trace_store
        self.settings = settings or getattr(gateway, "settings", None)

    def model_disclosure(self):
        settings = getattr(self.gateway, "settings", None) or self.settings
        if settings is None:
            from diabetes_platform.core.config import Settings

            settings = Settings(env_file=False, mode=self.mode)
        return disclosure(settings, self.mode)

    def check_consent(self, consent, *, assessment=False, history=False, memory=False, analysis=False):
        validate_consent(
            self.model_disclosure(), consent, assessment=assessment, history=history, memory=memory, analysis=analysis
        )

    async def assess(self, features, question, *, model_consent=None):
        # Refusal preserves local prediction and never starts retrieval or cloud advice.
        if model_consent is None or not model_consent.accepted:
            prediction = await asyncio.to_thread(self.predictor.predict, features)
            return {
                "prediction": prediction,
                "questionnaire": describe_features(prediction["features"]),
                "advice": {
                    "status": "unavailable",
                    "content": None,
                    "evidence": [],
                    "message": "未授权本次模型外发，仅完成本地预测；未请求大模型建议",
                },
                "llm_mode": self.mode,
            }
        with permitted(self.model_disclosure(), model_consent, assessment=True):
            return await self._assess(features, question)

    async def _assess(
        self, features, question
    ):  # 健康测评流程：预测风险 + 生成健康建议
        # predictor.predict 是同步阻塞的 sklearn 推理，用 to_thread 放到线程池执行，
        # 避免阻塞 FastAPI 事件循环导致其他请求排队
        prediction = await asyncio.to_thread(self.predictor.predict, features)
        questionnaire = describe_features(
            prediction["features"]
        )  # 把 16 项数值翻译成中文含义，供展示与 LLM 理解
        try:
            # 检索证据：把用户问题与一组固定兜底关键词拼接，提高对"测评/血糖/管理"类意图的召回
            sources = await self.knowledge.retrieve(
                question + " 糖尿病测评分数 血糖检查 健康管理 活动"
            )
            context = {
                "prediction": prediction,
                "questionnaire": questionnaire,
            }  # 提供给 LLM 的背景：分数 + 问卷含义
            # question 为空时让模型解释本次测评结果；advice 任务对应 AdviceContent 输出契约
            content = await self.gateway.generate(
                "advice", question or "请解释本次测评", context, sources
            )
            context_budget = content.pop("_context_budget", None)
            advice = {  # LLM 成功：组装可用状态的建议
                "status": "available",  # 状态：建议可用
                "content": content,  # 建议正文（summary/recommendations/follow_up/citations）
                "evidence": evidence_for(content, sources),  # 仅保留被引用的证据条目
                "message": "已根据本次信息和资料生成",  # 附带说明
                "context_budget": context_budget,
            }
        except (
            ModelUnavailable,
            AppError,
        ) as error:  # LLM 不可用（非 live、无证据、超时、格式/引用校验失败等）
            advice = {
                "status": "unavailable",
                "content": None,
                "evidence": [],
                "message": str(error),
            }  # 降级：无建议但不让整个测评失败
        return {
            "prediction": prediction,
            "questionnaire": questionnaire,
            "advice": advice,
            "llm_mode": self.mode,
        }  # 测评始终返回预测结果，建议部分视情况降级

    async def _answer(
        self,
        question,
        features=None,
        history=None,
        saved_prediction=None,
        *,
        concept_id=None,
        use_web=False,
        callback=None,
        personal_context=None,
        allow_retrieval_retry=False,
    ):
        from diabetes_platform.domain.health.query import HealthQueryWorkflow

        return await HealthQueryWorkflow(self).answer(
            question,
            features,
            history,
            saved_prediction,
            concept_id=concept_id,
            use_web=use_web,
            callback=callback,
            personal_context=personal_context,
            allow_retrieval_retry=allow_retrieval_retry,
        )

    async def answer(
        self,
        question,
        features=None,
        history=None,
        saved_prediction=None,
        actor_id=None,
        conversation_id=None,
        *,
        model_consent=None,
        concept_id=None,
        use_web=False,
        callback=None,
        personal_context=None,
        allow_retrieval_retry=False,
    ):
        with permitted(
            self.model_disclosure(),
            model_consent,
            assessment=features is not None or saved_prediction is not None,
            history=bool(history or (personal_context or {}).get("conversation_summary")),
            memory=bool((personal_context or {}).get("preferences")),
            analysis=bool((personal_context or {}).get("personal_analysis")),
        ):
            result = await self._answer(
                question,
                features,
                history,
                saved_prediction,
                concept_id=concept_id,
                use_web=use_web,
                callback=callback,
                personal_context=personal_context,
                allow_retrieval_retry=allow_retrieval_retry,
            )
        if (
            actor_id is not None
            and conversation_id is not None
            and self.trace_store is not None
        ):
            if (personal_context or {}).get("preferences"):
                result["_uses_memory"] = True
            trace_id = await asyncio.to_thread(
                self.trace_store.trace, actor_id, question, result, conversation_id
            )
            result = {**result, "trace_id": trace_id}
        return result


# 第一、二阶段原始流程学习批注，供阅读演进过程；当前执行顺序以query.py为准。
# 问答流程：允许个人会话传入有界历史与当时保存的预测
# 第一阶段单轮问答仍只使用当前问题
# 第二阶段：历史用户问题帮助理解“它、上面”等指代
# 历史只是检索线索，不能替代本次证据
# 完全没有命中证据
# 明确告知依据不足，绝不"无依据回答"
# 状态：证据不足
# 固定文案
# 无证据
# 默认无背景信息
# 用户携带了问卷特征
# 补充背景：预测分数 + 中文含义，让回答更个性化
# 已保存记录沿用当时分数与版本；临时问卷才重新预测
# 特征数值翻译成中文
# 个人服务已经限制历史条数和字符数；访客单轮为空列表
# demo 模式：不调用大模型，直接返回知识库原文摘录
# 收集各证据的原文摘录
# 遍历命中的证据
# 拼成"标题：正文"格式
# 返回离线摘录，明确标注未调用大模型
# 状态：演示摘录
# 换行拼接全部摘录
# 证据全部附上（未经过 LLM，无需过滤引用）
# live 模式：真实调用大模型生成回答
# answer 任务对应 AnswerContent 契约
# 成功：回答 + 仅被引用的证据
# 模型不可用（超时/格式/引用问题）
# 失败：返回错误信息与空证据
