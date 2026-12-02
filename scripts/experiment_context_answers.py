"""Bounded real-model comparison of frozen synthetic context packages.

This is an extraction/support experiment, not a medical answer benchmark.
"""

import argparse
import asyncio
import json
import re
import time
from pathlib import Path

from diabetes_platform.core.config import Settings
from diabetes_platform.domain.health.context import payload_messages
from diabetes_platform.infrastructure.llm.gateway import SYSTEM
from diabetes_platform.schemas.health import AnswerContent
from scripts.experiment_retrieval_language import digest, write_json


async def run(args):
    if not args.allow_live:
        raise ValueError("--allow-live is required for bounded paid model calls")
    rows = json.loads((args.engineering / "context.json").read_text(encoding="utf-8"))
    if len(rows) * 2 > args.max_model_calls:
        raise ValueError("Call budget must cover both arms without dropped cases")
    args.output.mkdir(parents=True, exist_ok=False)
    settings = Settings(mode="live")
    # Import only after application sets local cost-map policy.
    import os

    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    from litellm import acompletion

    manifest = {
        "input_sha256": digest(args.engineering / "context.json"),
        "model": settings.model,
        "calls_limit": args.max_model_calls,
        "temperature": 0,
        "max_output_tokens": 256,
        "data": "author_synthetic_codes_units_preferences_history_only",
        "system": "production_health_constraints_plus_identical_output_schema",
        "no_database_or_user_file_access": True,
    }
    write_json(args.output / "manifest.json", manifest)
    results = []
    gate = asyncio.Semaphore(2)
    system = (
        SYSTEM
        + '\n输出JSON：{"answer":"字符串","citations":["证据id"]}。只复述资料中有的样例代码和单位，没有就说未找到。'
    )

    async def once(row, arm):
        package = row["variants"][arm]
        query = "合成健康资料中的工程样例字段代码和单位是什么？只抄原文，不作医学解释。"
        messages = payload_messages(
            system, query, package["context"], package["sources"]
        )
        started = time.perf_counter()
        result = {"id": row["id"], "arm": arm, "status": "failed"}
        async with gate:
            try:
                response = await asyncio.wait_for(
                    acompletion(
                        model=settings.model,
                        api_base=settings.base_url,
                        api_key=settings.api_key,
                        messages=messages,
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
                result.update(
                    status="received",
                    raw_output=response.choices[0].message.content,
                    usage={
                        key: getattr(response.usage, key, None)
                        for key in (
                            "prompt_tokens",
                            "completion_tokens",
                            "total_tokens",
                        )
                    },
                )
                content = AnswerContent.model_validate_json(result["raw_output"])
                expected = f"AX-{int(row['id'].split('-')[-1]):02d}"
                allowed = {s["id"] for s in package["sources"]}
                used = set(content.citations)
                result.update(
                    status="completed",
                    output=content.model_dump(),
                    expected_code=expected,
                    correct_supported_extraction=expected in content.answer
                    and "test-unit" in content.answer
                    and bool(used)
                    and used <= allowed,
                    unknown_citation=not used <= allowed,
                    invented_code=any(
                        code != expected
                        for code in re.findall(r"AX-\d+", content.answer)
                    ),
                    usage={
                        key: getattr(response.usage, key, None)
                        for key in (
                            "prompt_tokens",
                            "completion_tokens",
                            "total_tokens",
                        )
                    },
                )
            except Exception as error:  # noqa: BLE001 - retain provider failures without exporting private diagnostics
                # Keep failed cases in denominator, never log keys/provider body.
                result["error_class"] = type(error).__name__
                if result["status"] == "received":
                    result["status"] = "invalid_output"
        result["elapsed_ms_including_local_queue"] = (
            time.perf_counter() - started
        ) * 1000
        results.append(result)
        with (args.output / "answers.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(result, ensure_ascii=False) + "\n")
        print(
            json.dumps(
                {
                    "completed_calls": len(results),
                    "id": row["id"],
                    "arm": arm,
                    "status": result["status"],
                }
            ),
            flush=True,
        )

    # Alternate launch order. Both variants use the same model and output rules.
    await asyncio.gather(
        *(
            once(row, arm)
            for i, row in enumerate(rows)
            for arm in (("before", "after") if i % 2 == 0 else ("after", "before"))
        )
    )
    metrics = {
        arm: {
            "cases": len(selected := [r for r in results if r["arm"] == arm]),
            "completed": sum(r["status"] == "completed" for r in selected),
            "received_outputs": sum("raw_output" in r for r in selected),
            "invalid_structure": sum(r["status"] == "invalid_output" for r in selected),
            "correct_supported_extraction": sum(
                r.get("correct_supported_extraction", False) for r in selected
            ),
            "unknown_citations": sum(
                r.get("unknown_citation", False) for r in selected
            ),
            "invented_codes": sum(r.get("invented_code", False) for r in selected),
            "provider_prompt_tokens": sum(
                r.get("usage", {}).get("prompt_tokens") or 0 for r in selected
            ),
        }
        for arm in ("before", "after")
    }
    report = {
        "status": "completed",
        "metrics": metrics,
        "actual_model_calls": len(results),
        "model": settings.model,
        "input_unchanged": digest(args.engineering / "context.json")
        == manifest["input_sha256"],
        "limits": [
            "12 deliberately long-parent synthetic extraction tasks, not representative health QA",
            "Automated literal-code and citation checks, not independent human or medical judgment",
            "Frozen prefit packages rendered with identical production health system constraints",
            "Provider token usage is separate from the reference Qwen2.5 tokenizer measurement",
            "Failures remain in denominator; model calls have no retries",
        ],
    }
    write_json(args.output / "report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engineering", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-live", action="store_true")
    parser.add_argument("--max-model-calls", type=int, default=24)
    asyncio.run(run(parser.parse_args()))
