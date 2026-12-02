# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""Optional local, authorized checkpoint SFT. Requires a separate CUDA environment."""

import argparse
import importlib.metadata
import json
from pathlib import Path

from training.contracts import checkpoint_digest, digest_bytes


def main(args):
    if args.unsloth:
        # Unsloth must patch the stack before transformers/peft/trl imports.
        from unsloth import FastLanguageModel

    import torch
    from datasets import load_dataset
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from trl import SFTConfig, SFTTrainer

    if not args.confirm_authorized or not torch.cuda.is_available():
        raise ValueError("confirm authorized local model/data and use a validated CUDA environment")
    if args.steps < 1 or args.max_length < 256:
        raise ValueError("steps must be positive and max-length must fit the reviewed prompt")
    if args.output.exists():
        raise ValueError("new output directory required; no implicit resume or overwrite")
    manifest = json.loads((args.data / "manifest.json").read_text(encoding="utf-8"))
    for split in ("train", "validation"):
        if digest_bytes((args.data / f"{split}.jsonl").read_bytes()) != manifest["splits"][split]["sha256"]:
            raise ValueError("reviewed dataset bytes changed")
    model_path = args.model.resolve(strict=True)
    base_sha256 = checkpoint_digest(model_path)
    tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True, trust_remote_code=False)
    if not tokenizer.chat_template:
        raise ValueError("checkpoint must provide a reviewed chat template")
    tokenizer.pad_token = tokenizer.pad_token or tokenizer.eos_token
    tokenizer.padding_side = "right"
    bf16 = torch.cuda.is_bf16_supported()
    dtype = torch.bfloat16 if bf16 else torch.float16
    kwargs = {"local_files_only": True, "trust_remote_code": False, "torch_dtype": dtype}
    if args.qlora:
        if args.deepspeed:
            raise ValueError("tutorial does not combine QLoRA with DeepSpeed; validate one route at a time")
        kwargs.update(
            quantization_config=BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_use_double_quant=True,
                bnb_4bit_compute_dtype=dtype,
            ),
            device_map={"": int(__import__("os").environ.get("LOCAL_RANK", "0"))},
        )
    if args.unsloth:
        if args.deepspeed:
            raise ValueError("Unsloth and DeepSpeed are separate optional tutorial routes")
        model, tokenizer = FastLanguageModel.from_pretrained(
            model_name=str(model_path),
            max_seq_length=args.max_length,
            dtype=dtype,
            load_in_4bit=args.qlora,
            local_files_only=True,
            trust_remote_code=False,
        )
        model = FastLanguageModel.get_peft_model(
            model,
            r=8,
            lora_alpha=16,
            lora_dropout=0.05,
            bias="none",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
            use_gradient_checkpointing="unsloth",
            random_state=42,
        )
        tokenizer.pad_token = tokenizer.pad_token or tokenizer.eos_token
        tokenizer.padding_side = "right"
    else:
        model = AutoModelForCausalLM.from_pretrained(model_path, **kwargs)
        if args.qlora:
            model = prepare_model_for_kbit_training(model)
        model = get_peft_model(
            model,
            LoraConfig(
                r=8, lora_alpha=16, lora_dropout=0.05, target_modules="all-linear", bias="none", task_type="CAUSAL_LM"
            ),
        )
    model.config.use_cache = False

    def rendered(row):
        # Match serving's no-thinking prompt. Standard prompt/completion avoids template assistant-mask assumptions.
        prefix = tokenizer.apply_chat_template(
            row["prompt"], tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
        completion = row["completion"][0]["content"] + tokenizer.eos_token
        if len(tokenizer(prefix + completion, add_special_tokens=False)["input_ids"]) > args.max_length:
            raise ValueError("example too long: reject it instead of truncating labels or field rules")
        return {"prompt": prefix, "completion": completion}

    dataset = load_dataset(
        "json", data_files={name: str(args.data / f"{name}.jsonl") for name in ("train", "validation")}
    )
    dataset = dataset.map(rendered, remove_columns=dataset["train"].column_names)
    config = SFTConfig(
        output_dir=str(args.output),
        max_steps=args.steps,
        per_device_train_batch_size=1,
        per_device_eval_batch_size=1,
        gradient_accumulation_steps=8,
        learning_rate=1e-4,
        max_length=args.max_length,
        completion_only_loss=True,
        packing=False,
        bf16=bf16,
        fp16=not bf16,
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        eval_strategy="steps",
        eval_steps=10,
        save_steps=10,
        save_total_limit=2,
        logging_steps=1,
        report_to="none",
        seed=42,
        data_seed=42,
        deepspeed=str(args.deepspeed) if args.deepspeed else None,
    )
    trainer = SFTTrainer(
        model=model,
        args=config,
        train_dataset=dataset["train"],
        eval_dataset=dataset["validation"],
        processing_class=tokenizer,
    )
    trainer.train()
    trainer.save_model(str(args.output / "adapter"))
    if trainer.is_world_process_zero():
        tokenizer.save_pretrained(args.output / "adapter")
        versions = {
            name: importlib.metadata.version(name)
            for name in ("torch", "transformers", "peft", "datasets", "accelerate", "trl")
        }
        for optional, enabled in (
            ("bitsandbytes", args.qlora),
            ("unsloth", args.unsloth),
            ("deepspeed", bool(args.deepspeed)),
        ):
            if enabled:
                versions[optional] = importlib.metadata.version(optional)
        (args.output / "run.json").write_text(
            json.dumps(
                {
                    "base_local_path": str(model_path),
                    "base_sha256": base_sha256,
                    "model_provenance": args.model_provenance,
                    "data_manifest": manifest,
                    "steps": args.steps,
                    "max_length": args.max_length,
                    "deepspeed": json.loads(args.deepspeed.read_text()) if args.deepspeed else None,
                    "qlora": args.qlora,
                    "unsloth": args.unsloth,
                    "versions": versions,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument(
        "--model-provenance",
        required=True,
        help="repository, immutable revision, license and local checkpoint hash record",
    )
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=20)
    parser.add_argument("--max-length", type=int, default=4096)
    parser.add_argument("--qlora", action="store_true")
    parser.add_argument("--unsloth", action="store_true")
    parser.add_argument("--deepspeed", type=Path)
    parser.add_argument("--confirm-authorized", action="store_true")
    main(parser.parse_args())
