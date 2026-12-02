# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Merge an authorized LoRA adapter into its exact unquantized base checkpoint."""

import argparse
import json
from pathlib import Path

from training.contracts import checkpoint_digest


def main(args):
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    if args.output.exists():
        raise ValueError("export directory must be new")
    run = json.loads(args.run.read_text(encoding="utf-8"))
    if Path(run["base_local_path"]).resolve() != args.model.resolve() or run["base_sha256"] != checkpoint_digest(
        args.model
    ):
        raise ValueError("adapter must be merged with the recorded exact base")
    model = AutoModelForCausalLM.from_pretrained(
        args.model, torch_dtype=torch.float32, local_files_only=True, trust_remote_code=False
    )
    merged = PeftModel.from_pretrained(model, args.adapter, local_files_only=True).merge_and_unload()
    merged.save_pretrained(args.output, safe_serialization=True, max_shard_size="2GB")
    AutoTokenizer.from_pretrained(args.model, local_files_only=True, trust_remote_code=False).save_pretrained(
        args.output
    )
    (args.output / "training_run.json").write_text(json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Merged export created; repeat comparison on the exact deployed artifact before release.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    main(parser.parse_args())
