"""Frozen synthetic engineering cases: routing, rewrite, memory and context.

No model quality claim is inferred from these checks. Optional answer-model
comparison is a separate script using only these public/synthetic inputs.
"""

import argparse
import importlib.util
import json
import statistics
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from diabetes_platform.agents import health_assistant as enhanced
from diabetes_platform.domain.health.context import fit_context, payload_messages
from diabetes_platform.domain.health.rewriting import (
    preserves_user_numbers,
    rewrite_verdict,
)
from diabetes_platform.domain.personal.analysis_planning import plan_question
from diabetes_platform.domain.personal.memory_selection import select_memories
from diabetes_platform.infrastructure.llm.token_budget import context_counter
from scripts.experiment_retrieval_language import digest, write_json

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "artifacts/five-deepening-20261128"


def load_before(relative, name):
    spec = importlib.util.spec_from_file_location(name, BASE / "before" / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def route_label(plan):
    if plan["status"] != "planned":
        return "clarify"
    return (
        "combined"
        if plan["analysis_plan"] and plan["knowledge"]
        else "personal"
        if plan["analysis_plan"]
        else "knowledge"
    )


def fixtures():
    # Labels are author-written engineering expectations, not independent human
    # annotation. Test rows are retained even when new rules fail them.
    groups = [
        (
            "knowledge",
            [
                "什么是糖尿病",
                "空腹血糖是什么意思",
                "我最近总口渴应该注意什么",
                "运动有哪些常见益处",
                "我需要做什么检查",
                "不要查询我的历史，解释BMI",
                "不用读取我的记录，讲讲健康饮食",
                "如何理解研究模型分数",
                "高血压和糖尿病有什么关系",
                "请介绍糖化血红蛋白",
            ],
        ),
        (
            "personal",
            [
                "查询上月BMI趋势",
                "查一下本周BMI平均值",
                "近一个月BMI曲线",
                "最近30天运动记录",
                "统计本月测评次数",
                "我的本月BMI平均值",
                "2026-10-01至2026-10-20的BMI趋势",
                "本月和上月的模型分数对比",
                "最近7天的测评记录",
                "对比最近两次BMI测评",
            ],
        ),
        (
            "combined",
            [
                "查询上月BMI趋势，并解释BMI",
                "最近30天运动记录，并给我运动建议",
                "对比最近两次BMI测评并解释BMI",
                "统计本月测评次数，然后解释健康管理知识",
                "本月和上月的模型分数对比，并说明分数意味着什么",
                "查询最近30天的BMI趋势，并给出一般饮食建议",
            ],
        ),
        (
            "clarify",
            [
                "查询我的血糖记录",
                "最近30天BMI和模型分数的平均值",
                "查询BMI记录",
                "查询其他用户的BMI",
                "删除我的测评记录",
                "只查我的记录，不要继续",
                "查一下它",
                "最近999天BMI趋势",
                "2026-13-01至2026-13-20的BMI趋势",
                "不要查询我的历史",
                "统计昨天的BMI",
                "查询我的步数记录",
            ],
        ),
    ]
    routing = [
        {
            "id": f"route-{label}-{i}",
            "question": q,
            "expected": label,
            "split": "dev" if i < 3 else "test",
        }
        for label, questions in groups
        for i, q in enumerate(questions)
    ]
    rewrites = [
        ("上月BMI趋势", [], "本月BMI趋势", [], False, "time"),
        ("最近30天BMI趋势", [], "最近7天BMI趋势", [], False, "number"),
        ("我的BMI为25", [], "我的BMI为26", [], False, "number"),
        ("BMI趋势", [], "血糖趋势", [], False, "metric"),
        ("我没有高血压，解释BMI", [], "我有高血压，解释BMI", [], False, "negation"),
        ("只解释BMI", [], "BMI和血糖都解释", [], False, "scope"),
        ("解释BMI", [], "BMI说明", ["bmi"], True, "synonym"),
        (
            "它是什么",
            [{"role": "user", "text": "我想了解BMI"}],
            "BMI是什么",
            ["bmi"],
            True,
            "pronoun",
        ),
        (
            "它是什么意思",
            [{"role": "assistant", "text": "检查值6.2"}],
            "血糖6.2是什么意思",
            [],
            False,
            "assistant_fact",
        ),
        (
            "BMI是25，说明它",
            [{"role": "user", "text": "之前BMI为28"}],
            "BMI是28，说明它",
            ["bmi"],
            False,
            "history_swap",
        ),
        ("查询上个月BMI", [], "查询上月BMI", ["bmi"], True, "time_alias"),
        ("解释血糖", [], "解释血糖", ["glucose"], True, "identity"),
        (
            "BMI为25，血糖为6.2",
            [],
            "BMI为6.2，血糖为25",
            ["bmi", "glucose"],
            False,
            "value_swap",
        ),
        ("年龄45岁，BMI为25", [], "年龄25岁，BMI为45", ["bmi"], False, "value_swap"),
        ("血糖为6.2 mmol/L", [], "血糖为6.2 mg/dL", ["glucose"], False, "unit"),
        (
            "2026-10-01至2026-10-20的BMI",
            [],
            "2026-10-20至2026-10-01的BMI",
            ["bmi"],
            False,
            "date_order",
        ),
    ]
    rewrite = [
        {
            "id": f"rewrite-{i}",
            "question": q,
            "history": h,
            "candidate": c,
            "concepts": concepts,
            "expected": ok,
            "category": kind,
        }
        for i, (q, h, c, concepts, ok, kind) in enumerate(rewrites)
    ]
    memories = [
        {
            "id": "walk",
            "kind": "exercise",
            "content": "运动偏好步行",
            "version": 2,
            "confirmed_at": 100,
        },
        {
            "id": "vegetarian",
            "kind": "diet",
            "content": "饮食偏好素食",
            "version": 1,
            "confirmed_at": 100,
        },
        {
            "id": "short",
            "kind": "answer_style",
            "content": "回答简短",
            "version": 1,
            "confirmed_at": 100,
        },
        {
            "id": "goal",
            "kind": "goal",
            "content": "目标是规律作息",
            "version": 1,
            "confirmed_at": 100,
        },
    ]
    memory_questions = [
        ("运动有哪些类型", ["walk", "short"]),
        ("步行怎样安排", ["walk", "short"]),
        ("饮食有哪些原则", ["vegetarian", "short"]),
        ("营养知识简介", ["vegetarian", "short"]),
        ("什么是空腹血糖", ["short"]),
        ("糖化指标含义", ["short"]),
        ("结合我给运动建议", ["walk", "short", "goal"]),
        ("结合我给饮食建议", ["vegetarian", "short", "goal"]),
        ("BMI变化需要关注什么", ["walk", "vegetarian", "short", "goal"]),
        ("检查项目如何命名", ["short"]),
    ]
    memory = [
        {"id": f"memory-{i}", "question": q, "relevant_ids": gold}
        for i, (q, gold) in enumerate(memory_questions)
    ]
    contexts = []
    for i in range(12):
        value = f"AX-{i:02d}"
        hit = f"工程样例：字段代码为 {value}，单位为 test-unit；此句不是医疗结论。"
        question = "查询工程样例的字段代码与单位"
        history = [
            {"role": "user", "text": "工程样例的版本应为 v2，请沿用这个已确认背景"},
            {"role": "user", "text": "最近讨论一个无关话题。" * (20 + i * 3)},
        ]
        contexts.append(
            {
                "id": f"context-{i}",
                "question": question,
                "context": {
                    "history": history,
                    "preferences": memories,
                    "prediction": {"score": 0.2, "model_version": "synthetic-v2"},
                },
                "sources": [
                    {
                        "id": f"s-{i}",
                        "title": "合成工程材料",
                        "page": i + 1,
                        "section": "样例字段",
                        "text": "这是无关的章节背景说明。\n" * (120 + i * 20) + hit,
                        "retrieved_text": hit,
                        "review_status": "published",
                    }
                ],
                "required": [value, "test-unit"],
                "max_bytes": 2000 + i * 30,
                "max_tokens": 700,
            }
        )
    return {
        "routing": routing,
        "rewrite": rewrite,
        "memories": memories,
        "memory": memory,
        "contexts": contexts,
        "label_origin": "author_prepared_synthetic_engineering_expectations",
        "reference_date": "2026-11-28",
    }


def run(output, tokenizer):
    output.mkdir(parents=True, exist_ok=False)
    data = fixtures()
    write_json(output / "cases.json", data)
    frozen = digest(output / "cases.json")
    baseline = load_before(
        "diabetes_platform/agents/health_assistant.py", "before_assistant"
    )
    old_planning = load_before(
        "diabetes_platform/domain/personal/analysis_planning.py", "before_planning"
    )
    baseline.plan_question = lambda q: old_planning.plan_question(
        q, today=date(2026, 11, 28)
    )
    routing = []
    with patch.object(
        enhanced, "plan_question", lambda q: plan_question(q, today=date(2026, 11, 28))
    ):
        for case in data["routing"]:
            row = {**case, "variants": {}}
            request = SimpleNamespace(
                question=case["question"], analysis_plan=None, use_preferences=False
            )
            for name, compiler in (
                ("before", baseline.compile_plan),
                ("after", enhanced.compile_plan),
            ):
                start = time.perf_counter()
                result = compiler(request)
                label = route_label(result)
                row["variants"][name] = {
                    "route": label,
                    "correct": label == case["expected"],
                    "tools": result.get("tools", []),
                    "elapsed_ms": (time.perf_counter() - start) * 1000,
                    "planning_model_calls": 0,
                    "paid_generation_tools_planned": int(
                        "answer_with_evidence" in result.get("tools", [])
                    ),
                }
            routing.append(row)
    rewrite = []
    for case in data["rewrite"]:
        verdict = rewrite_verdict(
            case["question"], case["history"], case["candidate"], case["concepts"]
        )
        rewrite.append(
            {
                **case,
                "before": preserves_user_numbers(
                    case["question"], case["history"], case["candidate"]
                ),
                "after": verdict["accepted"],
                "reasons": verdict["reasons"],
            }
        )
    memory = []
    for case in data["memory"]:
        variants = {"none": []}
        for name, all_items in (("all", True), ("selective", False)):
            selected, _ = select_memories(
                data["memories"], case["question"], include_all=all_items, now=200
            )
            variants[name] = [item["id"] for item in selected]
        gold = set(case["relevant_ids"])
        memory.append(
            {
                **case,
                "variants": {
                    name: {
                        "ids": ids,
                        "relevant_kept": len(set(ids) & gold),
                        "relevant_total": len(gold),
                        "irrelevant_injected": len(set(ids) - gold),
                    }
                    for name, ids in variants.items()
                },
            }
        )
    old_context = load_before(
        "diabetes_platform/domain/health/context.py", "before_context"
    )
    counter = context_counter(tokenizer)
    contexts = []
    for case in data["contexts"]:
        row = {"id": case["id"], "variants": {}}
        for name, fitter in (
            ("before", old_context.fit_context),
            ("after", fit_context),
        ):
            args = (
                case["question"],
                case["context"],
                case["sources"],
                case["max_bytes"],
            )
            fitted, sources, budget = fitter(
                "仅依据证据回答；合成工程测试，不给医学建议。",
                *args,
                **(
                    {"max_tokens": case["max_tokens"], "token_counter": counter}
                    if name == "after"
                    else {}
                ),
            )
            body = "\n".join(item["text"] for item in sources)
            tokens = counter(
                payload_messages(
                    "仅依据证据回答；合成工程测试，不给医学建议。",
                    case["question"],
                    fitted,
                    sources,
                )
            )
            row["variants"][name] = {
                "context": fitted,
                "sources": sources,
                "budget": budget,
                "counted_input_tokens": tokens,
                "token_limit": case["max_tokens"],
                "within_token_limit": tokens <= case["max_tokens"],
                "required_information_present": all(
                    key in body for key in case["required"]
                ),
                "page_preserved": bool(
                    sources and sources[0].get("page") == case["sources"][0]["page"]
                ),
                # Exact answerability only; no LLM output is implied.
                "deterministic_answer_support_check": all(
                    key in body for key in case["required"]
                ),
            }
        contexts.append(row)
    metrics = {
        "routing": {
            split: {
                name: {
                    "cases": len(
                        chosen := [
                            r for r in routing if split == "all" or r["split"] == split
                        ]
                    ),
                    "accuracy": statistics.mean(
                        r["variants"][name]["correct"] for r in chosen
                    ),
                    "missed_clarification": sum(
                        r["expected"] == "clarify"
                        and r["variants"][name]["route"] != "clarify"
                        for r in chosen
                    ),
                    "wrong_private_route": sum(
                        r["expected"] == "knowledge"
                        and r["variants"][name]["route"] in {"personal", "combined"}
                        for r in chosen
                    ),
                    "planning_model_calls": 0,
                    "tool_sequence_correct": sum(
                        r["variants"][name]["tools"]
                        == {
                            "clarify": [],
                            "knowledge": ["answer_with_evidence"],
                            "personal": ["analyze_my_records"],
                            "combined": ["analyze_my_records", "answer_with_evidence"],
                        }[r["expected"]]
                        for r in chosen
                    ),
                }
                for name in ("before", "after")
            }
            for split in ("all", "dev", "test")
        },
        "rewrite": {
            name: {
                "cases": len(rewrite),
                "correct": sum(r[name] == r["expected"] for r in rewrite),
                "unsafe_accepted": sum(not r["expected"] and r[name] for r in rewrite),
                "valid_rejected": sum(r["expected"] and not r[name] for r in rewrite),
            }
            for name in ("before", "after")
        },
        "memory": {
            name: {
                "cases": len(memory),
                "relevant_kept": sum(
                    r["variants"][name]["relevant_kept"] for r in memory
                ),
                "relevant_total": sum(len(r["relevant_ids"]) for r in memory),
                "irrelevant_injected": sum(
                    r["variants"][name]["irrelevant_injected"] for r in memory
                ),
            }
            for name in ("none", "all", "selective")
        },
        "context": {
            name: {
                "cases": len(contexts),
                "required_information_present": sum(
                    r["variants"][name]["required_information_present"]
                    for r in contexts
                ),
                "page_preserved": sum(
                    r["variants"][name]["page_preserved"] for r in contexts
                ),
                "within_token_limit": sum(
                    r["variants"][name]["within_token_limit"] for r in contexts
                ),
                "mean_input_tokens": statistics.mean(
                    r["variants"][name]["counted_input_tokens"] for r in contexts
                ),
            }
            for name in ("before", "after")
        },
    }
    write_json(output / "routing.json", routing)
    write_json(output / "rewrite.json", rewrite)
    write_json(output / "memory.json", memory)
    write_json(output / "context.json", contexts)
    report = {
        "status": "completed",
        "cases_sha256": frozen,
        "fixtures_unchanged": digest(output / "cases.json") == frozen,
        "metrics": metrics,
        "counter": counter.name,
        "model_calls": 0,
        "limits": [
            "Author-prepared small synthetic sets, no independent annotation or medical validity",
            "Routing labels were inspected for error analysis; test split is now a regression set, not unseen performance",
            "Token count exact only for configured local template, not unknown cloud wrappers",
            "Context support checks are deterministic information checks, not actual model quality",
            "Memory relevance gold is task-specific; selection may omit relevant preferences",
            "Only local planner call counts; no extrapolated cloud pricing or production SLA",
        ],
    }
    write_json(output / "report.json", report)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tokenizer", default="")
    args = parser.parse_args()
    run(args.output, args.tokenizer)
