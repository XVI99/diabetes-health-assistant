"""Gather, rank and fit evidence/history/preferences without altering known facts."""

import copy
import json
import re

from diabetes_platform.core.errors import ModelUnavailable
from diabetes_platform.domain.personal.memory_selection import select_memories


def payload_messages(system, question, context, sources):
    payload = json.dumps(
        {"question": question, "context": context, "evidence": sources},
        ensure_ascii=False,
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": payload}]


def payload_size(system, question, context, sources):
    return len(
        json.dumps(
            payload_messages(system, question, context, sources), ensure_ascii=False
        ).encode("utf-8")
    )


def _terms(text):
    words = set(re.findall(r"[a-z0-9_]+", text.lower()))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(run[i : i + 2] for i in range(len(run) - 1))
    return words - {"我的", "什么", "这个", "那个", "如何", "是否", "一下"}


def _relevance(question, text):
    query = _terms(question)
    return len(query & _terms(text)) / max(1, len(query))


def _evidence_options(row, question):
    """Keep whole sentences/rows, anchored on the retrieved small chunk.

    Character windows are a labelled last resort for unpunctuated text. An
    explicit retrieved_text is indivisible; omit the source if it cannot fit.
    """
    text = row.get("text", "")
    anchor = row.get("retrieved_text", "")
    if anchor and anchor not in text:
        text = anchor + "\n" + text
    yield {**row, "text": text}
    units = [
        m.group() for m in re.finditer(r"[^。！？\n]+[。！？\n]*|[。！？\n]+", text)
    ]
    if anchor:
        extras = [
            u
            for u in units
            if u.strip() and u.strip() not in anchor and anchor not in u
        ]
        extras.sort(key=lambda u: -_relevance(question, u))
        for count in range(min(4, len(extras)), -1, -1):
            yield {
                **row,
                "text": anchor + ("\n" + "".join(extras[:count]) if count else ""),
                "truncated": True,
                "selection": "matched_chunk_plus_sentences",
            }
        return
    ranked = sorted(
        enumerate(units), key=lambda pair: (-_relevance(question, pair[1]), pair[0])
    )
    for count in range(min(8, len(units)), 0, -1):
        yield {
            **row,
            "text": "".join(u for _, u in sorted(ranked[:count])),
            "truncated": True,
            "selection": "whole_sentences_or_rows",
        }
    if len(units) == 1 and len(text) > 128:
        # No sentence guarantee: explicitly record this limited fallback.
        for length in (1024, 512, 256, 128):
            if length < len(text):
                yield {
                    **row,
                    "text": text[:length],
                    "truncated": True,
                    "selection": "character_window",
                }


def fit_context(
    system,
    question,
    context,
    sources,
    max_bytes,
    *,
    max_tokens=None,
    token_counter=None,
):
    """Authorization precedes fitting. Budget covers rendered messages, not output."""
    fitted = copy.deepcopy(context)
    history = fitted.pop("history", [])
    preferences = fitted.pop("preferences", [])
    summary = fitted.pop("conversation_summary", None)
    fitted["history"] = []
    selected_preferences, preference_report = select_memories(preferences, question)
    if max_tokens is not None and token_counter is None:
        from diabetes_platform.infrastructure.llm.token_budget import ByteUpperBound

        token_counter = ByteUpperBound()

    def fits(ctx, evidence):
        return payload_size(system, question, ctx, evidence) <= max_bytes and (
            max_tokens is None
            or token_counter(payload_messages(system, question, ctx, evidence))
            <= max_tokens
        )

    if not fits(fitted, []):
        raise ModelUnavailable("已确认信息超过输入预算，请缩短本轮问题；系统未裁剪问卷")
    kept, decisions = [], []
    projection = (
        "id",
        "title",
        "url",
        "text",
        "source_type",
        "review_status",
        "retrieved_at",
        "page",
        "page_number",
        "pages",
        "section",
        "section_path",
        "version",
        "retrieved_text",
    )
    for source in sources:  # Preserve the trusted reranker order.
        row = {key: copy.deepcopy(source[key]) for key in projection if key in source}
        chosen = next(
            (
                option
                for option in _evidence_options(row, question)
                if option.get("text") and fits(fitted, kept + [option])
            ),
            None,
        )
        if chosen:
            kept.append(chosen)
        decisions.append(
            {
                "id": row.get("id"),
                "kept": chosen is not None,
                "selection": (chosen or {}).get(
                    "selection", "full" if chosen else "budget_excluded"
                ),
                "matched_chunk_preserved": bool(
                    chosen
                    and (
                        not row.get("retrieved_text")
                        or row["retrieved_text"] in chosen["text"]
                    )
                ),
            }
        )

    # Immutable facts and evidence precede optional preference/conversation data.
    kept_preferences = []
    for item in selected_preferences:
        trial = kept_preferences + [item]
        if fits({**fitted, "preferences": trial}, kept):
            kept_preferences = trial
    if kept_preferences:
        fitted["preferences"] = kept_preferences
    if summary and fits({**fitted, "conversation_summary": summary}, kept):
        fitted["conversation_summary"] = summary
    ranked_history = sorted(
        enumerate(history),
        key=lambda pair: (
            -(
                _relevance(question, str(pair[1].get("text", "")))
                + 0.05 * (pair[0] + 1) / max(1, len(history))
            ),
            -pair[0],
        ),
    )
    chosen_history = []
    for index, message in ranked_history:
        trial = sorted(chosen_history + [(index, message)])
        messages = [m for _, m in trial]
        if fits({**fitted, "history": messages}, kept):
            chosen_history = trial
    fitted["history"] = [m for _, m in sorted(chosen_history)]
    report = {
        "policy": "sectioned_relevance_v2",
        "unit": "utf8_bytes",
        "limit": max_bytes,
        "used": payload_size(system, question, fitted, kept),
        "source_ids": [item["id"] for item in kept],
        "history_messages": len(chosen_history),
        "history_indices": [i for i, _ in sorted(chosen_history)],
        "preferences": {
            **preference_report,
            "kept_after_budget": len(kept_preferences),
        },
        "evidence_selection": decisions,
        "trimmed": len(kept) != len(sources)
        or len(chosen_history) != len(history)
        or len(kept_preferences) != len(preferences)
        or (summary is not None and "conversation_summary" not in fitted)
        or any(item.get("truncated") for item in kept),
    }
    if max_tokens is not None:
        report["tokens"] = {
            "limit": max_tokens,
            "used": token_counter(payload_messages(system, question, fitted, kept)),
            "counter": getattr(token_counter, "name", "injected_counter"),
            "exact_for_configured_template": getattr(token_counter, "exact", False),
            "scope": "system_and_json_user_messages_with_generation_prompt",
        }
    assert fits(fitted, kept)
    return fitted, kept, report
