# 第3阶段实现；对应讲解见 doc/03 阶段教程。
"""Create a small reproducible retrieval readout without using an LLM judge."""

import argparse
import asyncio
import json
from pathlib import Path

from diabetes_platform.core.errors import ModelUnavailable

from diabetes_platform.application.container import Services
from diabetes_platform.core.config import Settings


def retrieval_scores(expected_url, sources):
    matches = [index for index, source in enumerate(sources, 1) if source["url"] == expected_url]
    return {"hit_at_3": int(bool(matches)), "reciprocal_rank": 1 / matches[0] if matches else 0}


async def main(args):
    settings = Settings(mode="live" if args.allow_live else "demo")
    if not args.allow_live:
        settings.embedding_model, settings.reranker_model = "", ""
        settings.hyde_enabled = False
    services = Services(settings)
    await services.start()
    try:
        cases = [json.loads(line) for line in args.cases.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not cases or len(cases) > 100:
            raise ValueError("评测集须包含1至100个已审核问题")
        rows = []
        for case in cases:
            sources = await services.knowledge.retrieve(case["question"])
            answer = None
            if args.allow_live:
                try:
                    content = await services.gateway.generate("answer", case["question"], {}, sources)
                    answer = {"status": "available", "answer": content["answer"], "citations": content["citations"]}
                except ModelUnavailable as error:
                    answer = {"status": "unavailable", "answer": str(error)}
            rows.append(
                {
                    **case,
                    "sources": sources,
                    "scores": retrieval_scores(case["expected_url"], sources),
                    "answer": answer,
                }
            )
        report = {
            "scope": "tiny_learning_set_not_clinical_benchmark",
            "live": args.allow_live,
            "count": len(rows),
            "hit_at_3": sum(row["scores"]["hit_at_3"] for row in rows) / len(rows),
            "mrr_at_3": sum(row["scores"]["reciprocal_rank"] for row in rows) / len(rows),
            "rows": rows,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({key: value for key, value in report.items() if key != "rows"}, ensure_ascii=False))
    finally:
        await services.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=Path("examples/retrieval_cases.jsonl"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/evaluation/retrieval.json"))
    parser.add_argument("--allow-live", action="store_true", help="显式允许模型与Embedding调用费用；默认不调用")
    asyncio.run(main(parser.parse_args()))
