"""Nine bounded real-model preference extraction calls, with synthetic data only."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from diabetes_platform.core.config import Settings
from diabetes_platform.domain.personal.memory_selection import select_memories
from scripts.experiment_five_depth import fixtures
from scripts.experiment_retrieval_language import write_json


class PreferenceAnswer(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    exercise: str | None
    diet: str | None
    answer_style: str | None
    goal: str | None


async def run(output, allow_live, max_calls):
    if not allow_live or max_calls < 9:
        raise ValueError(
            "Explicit --allow-live and a budget of at least 9 calls required"
        )
    output.mkdir(parents=True, exist_ok=False)
    settings = Settings(mode="live")
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    from litellm import acompletion

    items = fixtures()["memories"]
    scenarios = [
        {"id": "exercise", "question": "我想了解运动偏好", "required": ["exercise"]},
        {"id": "diet", "question": "我想了解饮食偏好", "required": ["diet"]},
        {
            "id": "four_preferences",
            "question": "结合我的BMI变化给建议，核对运动、饮食、回答风格和个人目标",
            "required": ["exercise", "diet", "answer_style", "goal"],
        },
    ]
    cases, rows = [], []
    calls = 0
    for scenario in scenarios:
        for arm in ("none", "all", "selective"):
            selected, _ = select_memories(
                items, scenario["question"], include_all=arm == "all", now=200
            )
            if arm == "none":
                selected = []
            cases.append({**scenario, "arm": arm, "memories": selected})
    write_json(output / "cases.json", cases)
    for case in cases:
        if calls >= min(max_calls, 9):
            raise ValueError("Actual model call limit exhausted")
        calls += 1
        row = {"id": case["id"], "arm": case["arm"], "status": "failed"}
        system = (
            "这是合成偏好提取工程实验，不做医学建议。只从本次memories逐字复制本轮required列出的偏好content；"
            "缺少的项和不在required的项必须为null，不根据常识猜。只输出JSON，四个字段为"
            "exercise、diet、answer_style、goal，值为字符串或null。"
        )
        try:
            response = await asyncio.wait_for(
                acompletion(
                    model=settings.model,
                    api_base=settings.base_url,
                    api_key=settings.api_key,
                    messages=[
                        {"role": "system", "content": system},
                        {
                            "role": "user",
                            "content": json.dumps(case, ensure_ascii=False),
                        },
                    ],
                    temperature=0,
                    max_tokens=256,
                    timeout=25,
                    num_retries=0,
                    response_format={"type": "json_object"},
                    extra_body={"enable_thinking": False}
                    if "aliyuncs.com" in settings.base_url
                    else {"chat_template_kwargs": {"enable_thinking": False}},
                ),
                30,
            )
            row["raw_output"] = response.choices[0].message.content
            row["usage"] = {
                k: getattr(response.usage, k, None)
                for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            }
            content = PreferenceAnswer.model_validate_json(
                row["raw_output"]
            ).model_dump()
            available = {item["kind"]: item["content"] for item in case["memories"]}
            global_gold = {item["kind"]: item["content"] for item in items}
            row.update(
                status="completed",
                output=content,
                task_relevant_available=sum(
                    kind in available for kind in case["required"]
                ),
                task_relevant_recovered=sum(
                    content[kind] == global_gold[kind] for kind in case["required"]
                ),
                task_relevant_total=len(case["required"]),
                unsupported_values=sum(
                    value is not None and value != available.get(kind)
                    for kind, value in content.items()
                ),
                irrelevant_fields_used=sum(
                    content[kind] is not None
                    for kind in content
                    if kind not in case["required"]
                ),
            )
        except Exception as error:  # noqa: BLE001 - retain failed attempts without provider diagnostics
            row["error_class"] = type(error).__name__
        rows.append(row)
        write_json(output / "answers.json", rows)
        print(
            json.dumps(
                {
                    "calls": calls,
                    "id": row["id"],
                    "arm": row["arm"],
                    "status": row["status"],
                }
            ),
            flush=True,
        )
    metrics = {
        arm: {
            "cases": len(selected := [row for row in rows if row["arm"] == arm]),
            "completed": sum(row["status"] == "completed" for row in selected),
            "relevant_recovered": sum(
                row.get("task_relevant_recovered", 0) for row in selected
            ),
            "relevant_total": sum(
                len(case["required"]) for case in cases if case["arm"] == arm
            ),
            "unsupported_values": sum(
                row.get("unsupported_values", 0) for row in selected
            ),
            "irrelevant_fields_used": sum(
                row.get("irrelevant_fields_used", 0) for row in selected
            ),
            "provider_prompt_tokens": sum(
                row.get("usage", {}).get("prompt_tokens") or 0 for row in selected
            ),
        }
        for arm in ("none", "all", "selective")
    }
    report = {
        "status": "completed",
        "model": settings.model,
        "actual_model_calls": calls,
        "metrics": metrics,
        "scope": "synthetic_literal_preference_extraction",
        "limits": [
            "3 deliberately constructed scenarios are not a clinical or conversational benchmark",
            "Null for missing preferences is correct behavior, not model failure",
            "If all and selective perform equally, only token/input reduction is demonstrated",
            "The selective cap can omit a useful fourth preference; do not hide this cost",
            "Lifecycle and stale-memory exclusion are separately tested with real local database operations",
        ],
    }
    write_json(output / "report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-live", action="store_true")
    parser.add_argument("--max-model-calls", type=int, default=9)
    args = parser.parse_args()
    asyncio.run(run(args.output, args.allow_live, args.max_model_calls))
