"""Local, inspectable routing. Models cannot expand the owner's data permissions."""

import re
import unicodedata

PERSONAL = re.compile(
    r"我|本人|历史|最近|过去|近[一二三四五六七八九十\d]|本月|这个月|上月|上个月|"
    r"本周|这周|上周|今天|昨天|上次|上一次|\d{4}[-年]\d{1,2}"
)
ACTION = re.compile(
    r"(?<!检)查|记录|测评|趋势|曲线|对比|比较|统计|平均|次数|汇总|变化|多少|几次"
)
EXPLANATION = re.compile(
    r"建议|如何|怎么|什么|解释|科普|注意|改善|意味着|知识|为什么|为何"
)
NEGATED_READ = re.compile(
    r"(?:不要|不用|不必|不需要|不想|不)(?:再)?(?:查询|查看|读取|查)"
)


def normalize_question(question):
    return unicodedata.normalize("NFKC", question).strip()


def route_question(question, *, explicit_analysis=False, intent=None):
    """Return one of four routes, with no SQL, dates or user identity from a model.

    Negated read clauses do not grant permission to access history. A model can
    request clarification, but a positive model flag cannot invent a personal
    request or override an explicitly local-only query.
    """
    text = normalize_question(question)
    clauses = re.split(r"[，,。；;！？!?\n]|然后|并且|同时|再结合", text)
    active = [
        part for part in clauses if part.strip() and not NEGATED_READ.search(part)
    ]
    usable = "；".join(active)
    if (
        not explicit_analysis
        and not PERSONAL.search(usable)
        and re.search(
            r"(?:查|统计).*(?:记录|测评|趋势|bmi|分数|它|那个)|^(?:bmi|模型分数).*(?:趋势|曲线|平均值)",
            usable,
            re.IGNORECASE,
        )
    ):
        return {
            "route": "clarify",
            "analysis": False,
            "knowledge": False,
            "reason": "missing_record_scope_or_reference",
        }
    analysis = bool(
        explicit_analysis or (PERSONAL.search(usable) and ACTION.search(usable))
    )
    knowledge = bool(EXPLANATION.search(usable)) if analysis else bool(usable)
    # Metric names in a records query do not by themselves request health advice.
    if not usable and not explicit_analysis:
        return {
            "route": "clarify",
            "analysis": False,
            "knowledge": False,
            "reason": "missing_positive_task",
        }
    if intent is not None and intent.needs_clarification:
        return {
            "route": "clarify",
            "analysis": False,
            "knowledge": False,
            "reason": "model_requested_clarification",
        }
    route = (
        "combined"
        if analysis and knowledge
        else "personal"
        if analysis
        else "knowledge"
    )
    return {
        "route": route,
        "analysis": analysis,
        "knowledge": knowledge,
        "reason": "confirmed_plan" if explicit_analysis else "local_scope_and_intent",
        "model_disagreed": bool(
            intent is not None
            and (intent.analysis != analysis or intent.knowledge != knowledge)
        ),
    }
