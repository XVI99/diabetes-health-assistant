"""Offline intent-policy regression. No records, model service or credentials used."""

import argparse
import json
from pathlib import Path
from uuid import uuid4

from diabetes_platform.agents.health_assistant import compile_plan
from diabetes_platform.core.config import ROOT
from diabetes_platform.schemas.assistant import AssistantRequest


def evaluate(cases):
    results = []
    for case in cases:
        request = AssistantRequest(
            question=case["question"],
            conversation_id=uuid4(),
            use_preferences=case.get("use_preferences", False),
        )
        actual = compile_plan(request)
        correct = actual["status"] == case["status"]
        if case["status"] == "planned":
            correct = correct and actual["tools"] == case["tools"]
        results.append(
            {
                "question": case["question"],
                "expected_status": case["status"],
                "actual_status": actual["status"],
                "tools": actual.get("tools", []),
                "passed": correct,
            }
        )
    return {
        "mode": "offline_local_intent_policy",
        "case_count": len(results),
        "passed": sum(row["passed"] for row in results),
        "cases": results,
        "notice": "小型固定规则回归集，不代表真实用户任务成功率、模型规划准确率或医学回答质量。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases",
        type=Path,
        default=ROOT / "data/evaluation/personal_assistant_cases.json",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = evaluate(json.loads(args.cases.read_text(encoding="utf-8")))
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    return 0 if report["passed"] == report["case_count"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
