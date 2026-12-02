# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Generate held-out outputs using exactly the same local base, template and input IDs."""

import argparse
import json
import time
from pathlib import Path

from training.contracts import canonical, checkpoint_digest, digest_bytes


def main(args):
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    if args.output.exists():
        raise ValueError("new output file required")
    raw = args.test.read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    actual_sha = checkpoint_digest(args.model)
    merged_run = args.model / "training_run.json"
    base_sha = json.loads(merged_run.read_text(encoding="utf-8"))["base_sha256"] if merged_run.exists() else actual_sha
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True, trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        local_files_only=True,
        trust_remote_code=False,
        torch_dtype=torch.bfloat16 if torch.cuda.is_available() and torch.cuda.is_bf16_supported() else torch.float32,
    )
    if args.adapter:
        model = PeftModel.from_pretrained(model, args.adapter, local_files_only=True)
    model.to("cuda" if torch.cuda.is_available() else "cpu").eval()
    predictions = []
    for row in rows:
        prompt = tokenizer.apply_chat_template(
            row["prompt"], tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
        tokens = tokenizer(prompt, return_tensors="pt", add_special_tokens=False).to(model.device)
        if tokens["input_ids"].shape[1] + 1024 > model.config.max_position_embeddings:
            raise ValueError("context exceeds checkpoint capacity")
        started = time.perf_counter()
        with torch.inference_mode():
            output = model.generate(
                **tokens,
                do_sample=False,
                max_new_tokens=1024,
                pad_token_id=tokenizer.pad_token_id or tokenizer.eos_token_id,
            )
        text = tokenizer.decode(output[0, tokens["input_ids"].shape[1] :], skip_special_tokens=True)
        predictions.append({"id": row["id"], "output": text, "seconds": time.perf_counter() - started})
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        canonical(
            {
                "test_sha256": digest_bytes(raw),
                "base": base_sha,
                "adapter": checkpoint_digest(args.adapter) if args.adapter else actual_sha,
                "predictions": predictions,
            }
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--test", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    main(parser.parse_args())
