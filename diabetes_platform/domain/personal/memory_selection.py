"""Select only confirmed owner-scoped preferences; no medical fact extraction."""

import re
import time

DOMAINS = {
    "exercise": r"运动|活动|步行|跑步|游泳|骑车|锻炼|行走|步数",
    "diet": r"饮食|营养|食物|吃|口味|素食|膳食|餐",
}
WEIGHT = re.compile(r"bmi|体重|减重|减肥|肥胖|体质|身体质量", re.IGNORECASE)
PERSONAL_ADVICE = re.compile(r"建议|改善|目标|计划|关注|注意|管理|结合我|适合我")
KINDS = {"exercise", "diet", "answer_style", "goal"}


def select_memories(items, question, *, include_all=False, limit=3, now=None):
    """Deterministic relevance policy, with expiry/version checks before ranking.

    The repository must first establish owner, storage consent and profile
    revision. This function is not an authorization boundary or a diagnosis.
    The score is an engineering policy, not a trained relevance probability.
    """
    now = time.time() if now is None else now
    if not 1 <= limit <= 4:
        raise ValueError("Preference selection limit must be 1..4")
    newest = {}
    rejected = {"expired": 0, "superseded": 0, "unsupported": 0, "irrelevant": 0}
    for item in items:
        kind = item.get("kind")
        if kind not in KINDS or not isinstance(item.get("content"), str):
            rejected["unsupported"] += 1
            continue
        if item.get("expires_at") is not None and item["expires_at"] <= now:
            rejected["expired"] += 1
            continue
        current = newest.get(kind)
        key = (
            item.get("version", 0),
            item.get("confirmed_at", 0),
            str(item.get("id", "")),
        )
        if current is not None:
            rejected["superseded"] += 1
            previous = (
                current.get("version", 0),
                current.get("confirmed_at", 0),
                str(current.get("id", "")),
            )
            if key <= previous:
                continue
        newest[kind] = item
    ranked = []
    for kind, item in newest.items():
        if include_all:
            score, reason = 1.0, "explicit_all_baseline"
        elif kind == "answer_style":
            score, reason = 1.0, "response_style"
        elif kind == "goal":
            score, reason = (
                (0.7, "personal_advice")
                if PERSONAL_ADVICE.search(question)
                else (0.0, "unrelated")
            )
        elif re.search(DOMAINS[kind], question):
            score, reason = 1.0, "explicit_domain"
        elif WEIGHT.search(question):
            score, reason = 0.75, "weight_related_domain"
        elif PERSONAL_ADVICE.search(question):
            score, reason = 0.5, "general_personal_advice"
        else:
            score, reason = 0.0, "unrelated"
        if score == 0:
            rejected["irrelevant"] += 1
        else:
            ranked.append((score, kind, item, reason))
    ranked.sort(key=lambda row: (-row[0], row[1], str(row[2].get("id", ""))))
    chosen = ranked if include_all else ranked[:limit]
    return [row[2] for row in chosen], {
        "policy": "all" if include_all else "relevance_v1",
        "candidate_count": len(items),
        "selected_count": len(chosen),
        "dropped_for_limit": len(ranked) - len(chosen),
        "rejected": rejected,
        "decisions": [
            {"id": row[2].get("id"), "kind": row[1], "score": row[0], "reason": row[3]}
            for row in ranked
        ],
    }
