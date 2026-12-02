# 第3阶段实现；对应讲解见 doc/03 阶段教程。
"""Optional RAGAS 0.4 collections evaluation of exported live answers."""

import argparse
import asyncio
import json
import os
from pathlib import Path


async def evaluate(args):
    if not args.allow_live:
        raise SystemExit("RAGAS会调用裁判模型，须显式填写--allow-live")
    from openai import AsyncOpenAI
    from ragas.llms import llm_factory
    from ragas.metrics.collections import Faithfulness

    report = json.loads(args.input.read_text(encoding="utf-8"))
    if not report.get("live"):
        raise ValueError("离线摘录不能冒充生成式回答评测，请先产生live评测样本")
    async with AsyncOpenAI(
        api_key=os.environ["EVAL_API_KEY"], base_url=os.environ["EVAL_BASE_URL"], timeout=40, max_retries=0
    ) as client:
        judge = llm_factory(os.environ["EVAL_MODEL"], client=client)
        metric = Faithfulness(llm=judge)
        results = []
        for row in report["rows"]:
            answer = row["answer"]
            if answer["status"] != "available" or not row["sources"]:
                results.append({"question": row["question"], "status": "not_evaluated"})
                continue
            value = await asyncio.wait_for(
                metric.ascore(
                    user_input=row["question"],
                    response=answer["answer"],
                    retrieved_contexts=[item["text"] for item in row["sources"]],
                ),
                timeout=180,
            )
            results.append({"question": row["question"], "status": "scored", "faithfulness": float(value.value)})
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(
                {
                    "judge_model": os.environ["EVAL_MODEL"],
                    "metric": "faithfulness",
                    "rows": results,
                    "notice": "模型裁判意见，不等于临床正确性",
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=Path("artifacts/evaluation/retrieval.json"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/evaluation/ragas.json"))
    parser.add_argument("--allow-live", action="store_true")
    asyncio.run(evaluate(parser.parse_args()))
