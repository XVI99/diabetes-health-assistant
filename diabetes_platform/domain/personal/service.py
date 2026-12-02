"""Owner-scoped records and bounded conversation context."""

# 模块说明：按归属人（owner-scoped）管理测评记录与会话，并把对话上下文限制在有界范围内。
import asyncio  # 标准库：to_thread 把同步仓储调用丢进线程池，不阻塞事件循环

from diabetes_platform.core.errors import (
    AppError,  # 项目自定义应用异常（携带 HTTP 状态码）
)
from diabetes_platform.domain.health.features import (
    SCHEMA_VERSION,  # 当前字段方案版本（比较/校验用）
)


class PersonalService:  # 个人数据领域服务：在健康服务之上叠加"落库、归属校验、历史上下文"
    def __init__(
        self, store, health
    ):  # 依赖注入：store=PersonalStore（持久化），health=HealthService（测评/问答）
        self.store, self.health = store, health  # 同时保存两个依赖

    async def assess(
        self, user_id, features, question, *, model_consent=None
    ):  # 登录版测评：先跑健康测评，再按归属人落库
        result = await self.health.assess(
            features, question, model_consent=model_consent
        )  # 执行原测评流程（预测+建议），得到完整结果
        saved = await asyncio.to_thread(
            self.store.save_assessment, user_id, result
        )  # 同步落库放线程池：存进 assessments 表并拿到 id/时间
        return {
            **result,
            "record_id": saved["id"],
            "created_at": saved["created_at"],
        }  # 在结果上追加记录 id 与创建时间，前端据此关联历史

    def compare(
        self, user_id, left, right
    ):  # 对比两次测评记录（left/right 为记录 id），输出字段变化与分数差
        before = self.store.assessment(
            user_id, left
        )  # 取前一次记录（归属双条件校验，不是本人的 404）
        after = self.store.assessment(user_id, right)  # 取后一次记录
        a, b = (
            before["result"]["prediction"],
            after["result"]["prediction"],
        )  # 各取预测部分（分数+特征+版本）
        comparable = (
            a["model_version"] == b["model_version"]
            and a["schema_version"] == b["schema_version"]
        )  # 只有模型版本与字段方案都相同，分数差才有可比性
        changes = []  # 收集逐字段变化
        for name in a["features"]:  # 遍历前一次的全部特征字段
            if a["features"][name] != b["features"][name]:  # 前后值不同才记录
                changes.append(
                    {
                        "field": name,
                        "before": a["features"][name],
                        "after": b["features"][name],
                    }
                )  # 记下字段名与前后值
        return {  # 组装对比结果
            "comparable": comparable,  # 是否可严格比较（版本一致）
            "score_delta": b["score"] - a["score"]
            if comparable
            else None,  # 分数差：仅版本一致才计算，否则 None 不给假数
            "changes": changes,  # 字段级变化列表
            "notice": "字段与分数变化不是因果解释；不同模型版本不直接计算分数差。",  # 免责：变化≠因果，版本不同不算差
        }

    async def turn(
        self,
        user_id,
        conversation_id,
        question,
        *,
        concept_id=None,
        use_web=False,
        callback=None,
        model_consent=None,
        use_preferences=False,
    ):  # 会话内提问一轮：查归属 -> 拼有界历史 -> 问答 -> 落库
        conversation = await asyncio.to_thread(
            self.store.conversation, user_id, conversation_id
        )  # 取会话（归属校验；拿到 revision 用于乐观锁）
        rows = await asyncio.to_thread(
            self.store.recent_messages, user_id, conversation_id
        )  # 取最近 12 条消息（线程池执行）
        history, budget = (
            [],
            6000,
        )  # 历史上下文数组；budget=6000 字符预算，硬性限制上下文长度（防 token 失控）
        for row in reversed(
            rows
        ):  # rows 已按时间正序；从最新往回遍历（最近的消息优先保留）
            content = row["content"]  # 该消息内容 JSON
            if row["role"] == "assistant" and content.get("status") not in {
                "available",
                "demo_excerpt",
            }:  # 跳过"失败/不可用"的助手回复，不让错误信息污染后续上下文
                continue
            text = content.get(
                "text", content.get("answer", "")
            )  # 取消息文本：问答类存 text，测评建议类存 answer，都没有则空串
            if (
                len(text) > budget
            ):  # 剩余预算装不下这条 -> 提前终止（更早的消息即使有也不再要）
                break
            history.insert(
                0, {"role": row["role"], "text": text}
            )  # insert(0) 头插：因为是从新到旧收集，头插保证最终按时间正序
            budget -= len(text)  # 扣减字符预算
        personal_context = {}
        memory = getattr(self, "memory", None)
        profile_revision = None
        if memory is not None:
            profile_revision = (await asyncio.to_thread(memory.repository.profile, user_id))["revision"]
            prepared = await asyncio.to_thread(memory.history, user_id, conversation_id)
            history = prepared["history"]
            if prepared["conversation_summary"]:
                personal_context["conversation_summary"] = prepared["conversation_summary"]
            if use_preferences:
                recalled = await asyncio.to_thread(memory.recall, user_id, question)
                personal_context["preferences"] = [
                    {key: item[key] for key in ("id", "kind", "content", "version")}
                    for item in recalled["items"]
                ]
        features, saved_prediction = None, None  # 默认无个性化背景
        if conversation["assessment_id"]:  # 会话关联了测评记录 -> 用它做个性化背景
            assessment = await asyncio.to_thread(
                self.store.assessment, user_id, conversation["assessment_id"]
            )  # 取关联测评（归属校验）
            saved_prediction = assessment["result"][
                "prediction"
            ]  # 取当时的预测结果（分数+特征）
            if (
                saved_prediction["schema_version"] != SCHEMA_VERSION
            ):  # 旧方案版本的字段含义可能已改变
                raise AppError(
                    "旧版问卷需使用对应版本查看，不能用当前字段解释", 409
                )  # 409：拒绝用新解释套旧数据
            features = saved_prediction[
                "features"
            ]  # 通过版本校验后，取出当时特征供个性化回答
        answer = await self.health.answer(
            question,
            features,
            history,
            saved_prediction,
            model_consent=model_consent,
            actor_id=user_id,
            conversation_id=conversation_id,
            concept_id=concept_id,
            use_web=use_web,
            callback=callback,
            personal_context=personal_context,
        )  # 调健康服务生成回答（带特征+历史上下文）
        if personal_context.get("preferences"):
            answer["_uses_memory"] = True
        try:
            await asyncio.to_thread(  # 落库放线程池
                self.store.append_turn,
                user_id,
                conversation_id,
                conversation["revision"],
                question,
                answer,  # 乐观锁：带上先前取到的 revision，版本不符 409
                expected_profile_revision=profile_revision,
            )
        except AppError:
            if answer.get("trace_id"):
                await asyncio.to_thread(
                    self.health.trace_store.discard_trace, user_id, answer["trace_id"]
                )
            raise
        return answer  # 返回本轮回答（含状态与证据）
