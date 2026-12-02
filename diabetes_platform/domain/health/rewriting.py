"""Conservative numeric provenance for optional model question rewriting."""

import re
import unicodedata
from collections import Counter

NUMBER = re.compile(r"(?<![\d.])[+-]?\d+(?:\.\d+)?%?")
TIME = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}|(?:最近|过去|近)\s*[一二三四五六七八九十百\d]+\s*(?:天|周|个月|月|次)"
    r"|上个月|这个月|上月|本月|上周|本周|这周|今天|昨天|前天|上一次|上次"
)
METRICS = {
    "bmi": r"\bbmi\b|身体质量指数",
    "score": r"模型分数|测评分数|研究分数|风险分数|预测分数",
    "count": r"测评次数|记录数量|记录数",
    "blood_pressure": r"血压|高血压",
    "glucose": r"血糖",
    "hba1c": r"糖化|hba1c|糖化血红蛋白",
}
VALUE_FIELDS = {
    "fasting_glucose": r"空腹血糖",
    "post_meal_glucose": r"(?:餐后|饭后)(?:两小时|2小时)?血糖",
    "hba1c": r"糖化血红蛋白|hba1c|糖化",
    "bmi": r"身体质量指数|bmi",
    "score": r"模型分数|测评分数|研究分数|风险分数|预测分数",
    "glucose": r"血糖",
    "pressure": r"血压",
    "age": r"年龄",
    "weight": r"体重",
    "height": r"身高",
}


def value_bindings(text):
    """Conservative local field-value-unit bindings, not a medical parser."""
    fields = "|".join(
        f"(?P<{name}>{pattern})" for name, pattern in VALUE_FIELDS.items()
    )
    pattern = re.compile(
        rf"(?:{fields})(?:为|是|约|等于|数值|目前|当前|现在|从|由|[=:：\s])*"
        r"(?P<value>[+-]?\d+(?:\.\d+)?%?)\s*"
        r"(?P<unit>mmol/l|mg/dl|mmhg|kg|cm|公斤|千克|厘米|岁|斤|米)?",
        re.IGNORECASE,
    )
    return Counter(
        (
            next(name for name in VALUE_FIELDS if match[name] is not None),
            match["value"],
            match["unit"] or "",
        )
        for match in pattern.finditer(text)
    )


def rewrite_verdict(question, history, rewritten, confirmed_concepts=()):
    """Conservative syntactic provenance; not a proof of medical equivalence."""
    from diabetes_platform.domain.health.concepts import matches

    def norm(value):
        return unicodedata.normalize("NFKC", value).lower().strip()

    original, candidate = norm(question), norm(rewritten)
    user_history = [
        norm(item.get("text", ""))
        for item in history or []
        if item.get("role") == "user"
    ]
    allowed = "\n".join([original, *user_history])
    reasons = []
    if not candidate or len(candidate) > 1000:
        reasons.append("invalid_length")
    if not preserves_user_numbers(question, history, rewritten):
        reasons.append("introduced_number")
    # Existing values may not silently disappear or be replaced by another
    # number which happens to occur elsewhere in the user's history.
    if not set(NUMBER.findall(original)) <= set(NUMBER.findall(candidate)):
        reasons.append("dropped_current_number")
    if value_bindings(original) - value_bindings(candidate):
        reasons.append("changed_field_value_or_unit")
    if value_bindings(candidate) - value_bindings(allowed):
        reasons.append("introduced_field_value_or_unit")
    original_dates = re.findall(r"\d{4}-\d{1,2}-\d{1,2}", original)
    candidate_dates = re.findall(r"\d{4}-\d{1,2}-\d{1,2}", candidate)
    if original_dates and original_dates != candidate_dates:
        reasons.append("changed_date_order_or_count")

    def times(value):
        replacements = {
            "上个月": "上月",
            "这个月": "本月",
            "这周": "本周",
            "上一次": "上次",
        }
        return {
            replacements.get(item, item.replace(" ", ""))
            for item in TIME.findall(value)
        }

    if not times(original) <= times(candidate):
        reasons.append("dropped_time")
    if not times(candidate) <= times(allowed):
        reasons.append("introduced_time")
    for pattern in METRICS.values():
        if re.search(pattern, original, re.IGNORECASE | re.ASCII) and not re.search(
            pattern, candidate, re.IGNORECASE | re.ASCII
        ):
            reasons.append("dropped_metric")
        if re.search(pattern, candidate, re.IGNORECASE | re.ASCII) and not re.search(
            pattern, allowed, re.IGNORECASE | re.ASCII
        ):
            reasons.append("introduced_metric")
    confirmed = set(confirmed_concepts)
    current_concepts = {item["id"] for item in matches(question)}
    allowed_concepts = confirmed | current_concepts
    rewritten_concepts = {item["id"] for item in matches(rewritten)}
    if not rewritten_concepts <= allowed_concepts:
        reasons.append("introduced_concept")
    if not current_concepts <= rewritten_concepts:
        reasons.append("dropped_concept")
    protected = re.findall(
        r"(?:没有|尚未|不曾|未曾|不要|不需要|仅|只|不)[^，,。；;！？!?\n]{1,24}",
        original,
    )
    if any(part not in candidate for part in protected):
        reasons.append("changed_negative_or_only_condition")
    return {
        "accepted": not reasons,
        "reasons": sorted(set(reasons)),
        "method": "syntactic_provenance_not_semantic_judgment",
    }


def preserves_user_numbers(question, history, rewritten):
    """Allow only complete numeric literals from this question or USER messages.

    This is a syntactic guard, not a medical fact checker. It deliberately avoids
    rounding/conversion and does not treat an earlier assistant answer as a fact.
    """

    def numbers(text):
        return set(NUMBER.findall(unicodedata.normalize("NFKC", text)))

    allowed = numbers(question)
    for message in history or []:
        if message.get("role") == "user":
            allowed.update(numbers(message.get("text", "")))
    return numbers(rewritten) <= allowed
