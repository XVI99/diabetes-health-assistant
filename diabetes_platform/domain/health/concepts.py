"""Resolve health vocabulary and conversational references without inventing findings."""

import re

from diabetes_platform.core.errors import AppError

# 这是一份术语目录，不是诊断规则；别名只用于理解提问，不能据此补填问卷或检验结果。
CONCEPTS = (
    {
        "id": "hba1c",
        "label": "糖化血红蛋白（HbA1c）",
        "aliases": ["糖化血红蛋白", "糖化血色素", "hba1c", "糖化"],
    },
    {
        "id": "fasting_glucose",
        "label": "空腹血糖",
        "aliases": ["空腹血糖", "空腹葡萄糖", "fpg"],
    },
    {
        "id": "postmeal_glucose",
        "label": "餐后血糖",
        "aliases": ["餐后血糖", "饭后血糖"],
    },
    {
        "id": "ogtt",
        "label": "口服葡萄糖耐量试验（OGTT）",
        "aliases": ["糖耐量", "ogtt", "葡萄糖耐量"],
    },
    {
        "id": "bmi",
        "label": "身体质量指数（BMI）",
        "aliases": ["bmi", "身体质量指数", "体质指数"],
    },
    {"id": "blood_pressure", "label": "血压", "aliases": ["血压", "高血压", "highbp"]},
    {
        "id": "type2",
        "label": "2型糖尿病",
        "aliases": ["2型糖尿病", "二型糖尿病", "Ⅱ型糖尿病", "t2dm"],
    },
    {
        "id": "retinopathy",
        "label": "糖尿病视网膜病变",
        "aliases": ["视网膜病变", "糖尿病眼病"],
    },
    {"id": "diabetic_foot", "label": "糖尿病足", "aliases": ["糖尿病足"]},
    {
        "id": "kidney",
        "label": "糖尿病肾脏相关知识",
        "aliases": ["糖尿病肾病", "肾脏", "肾功能"],
    },
    {
        "id": "nutrition",
        "label": "饮食与营养",
        "aliases": ["饮食", "营养", "吃饭", "膳食"],
    },
    {
        "id": "activity",
        "label": "身体活动",
        "aliases": ["运动", "身体活动", "行走困难", "活动限制"],
    },
    {
        "id": "prediction",
        "label": "研究模型测评分数",
        "aliases": ["模型分数", "测评分数", "预测分数", "研究模型"],
    },
)
BY_ID = {item["id"]: item for item in CONCEPTS}
MEASUREMENTS = {
    "hba1c",
    "fasting_glucose",
    "postmeal_glucose",
    "ogtt",
    "bmi",
    "blood_pressure",
    "prediction",
}
REFERENCE = re.compile(
    r"这个(?:指标|检查|数值|分数|病)?|那个(?:指标|检查)?|它(?:们)?|上述|上面(?:的)?|这项|该指标"
)
HEALTH_REFERENCE = re.compile(
    r"(?:这个|那个|上述|上面(?:的)?|这项|该)(?:指标|检查|数值|分数|病)"
)
LOCAL_SUBJECT = re.compile(
    r"问卷|报告|资料|记录|文件|账号|账户|会话|模型|系统|权限|授权"
)
NAMED_LOCAL_REFERENCE = re.compile(
    r"(?:这个|那个|上述|上面(?:的)?|这项)(?:问卷|报告|资料|记录|文件|账号|账户|会话|模型|系统|权限|授权)"
)


def needs_health_reference_resolution(question):
    """Resolve health pronouns without turning a named file/record into a measurement.

    This only controls language clarification; it never grants data access or consent.
    Explicit measurement references still require the normal ambiguity checks.
    """
    reference = REFERENCE.search(question)
    if reference is None:
        return False
    if HEALTH_REFERENCE.search(question):
        return True
    if NAMED_LOCAL_REFERENCE.search(question):
        return False
    return LOCAL_SUBJECT.search(question[: reference.start()]) is None


def matches(text):
    lowered = text.lower()
    return [
        item
        for item in CONCEPTS
        if any(alias.lower() in lowered for alias in item["aliases"])
    ]


def understand(question, history=None, concept_id=None):
    """歧义返回候选；没有明确实体的通用问题仍允许检索。"""
    if concept_id is not None and concept_id not in BY_ID:
        raise AppError("所选健康概念不在当前目录中", 422)
    current = matches(question)
    if concept_id:
        selected = BY_ID[concept_id]
        return {
            "status": "resolved",
            "question": question,
            "rewritten_question": REFERENCE.sub(selected["label"], question)
            + "；本次明确讨论："
            + selected["label"],
            "concepts": [selected["id"]],
            "options": [],
        }
    candidates = []
    if needs_health_reference_resolution(question) and not current:
        for message in reversed(history or []):
            if message.get("role") != "user":
                continue
            candidates = matches(message.get("text", ""))
            if candidates:
                break
        if "指标" in question or "检查" in question:
            candidates = [item for item in candidates if item["id"] in MEASUREMENTS]
        if len(candidates) == 1:
            current = candidates
            question = REFERENCE.sub(candidates[0]["label"], question)
        else:
            candidates = candidates or [
                BY_ID[key]
                for key in ("hba1c", "fasting_glucose", "postmeal_glucose", "bmi")
            ]
            return {
                "status": "needs_clarification",
                "question": question,
                "rewritten_question": question,
                "concepts": [],
                "options": [
                    {"id": item["id"], "label": item["label"]}
                    for item in candidates[:6]
                ],
            }
    rewritten = question
    for item in current:
        for alias in sorted(item["aliases"], key=len, reverse=True):
            if alias.lower() in rewritten.lower() and item["label"] not in rewritten:
                rewritten = re.sub(
                    re.escape(alias), item["label"], rewritten, flags=re.IGNORECASE
                )
                break
    return {
        "status": "resolved",
        "question": question,
        "rewritten_question": rewritten,
        "concepts": [item["id"] for item in current],
        "options": [],
    }


def public_search_query(question):
    """只外发目录概念和固定意图词；不发送姓名、问卷、检查数值或对话历史。"""
    concepts = matches(question)
    topics = " ".join(item["label"] for item in concepts[:3]) or "糖尿病健康教育"
    intents = [
        word
        for word in ("检查", "预防", "饮食", "运动", "指南", "并发症", "含义")
        if word in question
    ]
    return topics + " " + " ".join(intents)
