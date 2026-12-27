#!/usr/bin/env python3
"""
RTX 4090 (24 GB VRAM) 4-bit QLoRA Fine-Tuning Script for `sarvamai/sarvam-m` (Apache 2.0).

Trains the model specifically on:
  - Text-to-SQL against the EthnoPharma Knowledge Graph schema (English and Hindi)
  - Cross-Cultural Translation and Function Concordance synthesis
  - Multilingual ethnobotanical JSON extraction
  - Strictly grounded citation synthesis and empty-result abstention

Memory Profile on RTX 4090 (24 GB):
  - 4-bit NF4 base weights (~13.5 GB)
  - LoRA r=16, alpha=32 + gradient checkpointing + paged_adamw_8bit (~4-5 GB)
  - Batch size 1 x grad_accum 16, max_seq_len 1536 (~19-20 GB peak VRAM)
"""

import argparse
import inspect
import json
import math
import torch
from datasets import Dataset
from peft import LoraConfig, prepare_model_for_kbit_training
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
from trl import SFTConfig, SFTTrainer


def load_tokenizer(model_id: str):
    try:
        tok = AutoTokenizer.from_pretrained(model_id, use_fast=True, fix_mistral_regex=True)
    except TypeError:
        tok = AutoTokenizer.from_pretrained(model_id, use_fast=True)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    tok.padding_side = "right"
    return tok


def load_prompt_completion_dataset(path: str, tokenizer) -> Dataset:
    """Format chat messages with enable_thinking=False into prompt/completion pairs for completion-only loss."""
    records = []
    bos = tokenizer.bos_token or ""
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            msgs = obj["messages"]
            try:
                prompt_txt = tokenizer.apply_chat_template(
                    msgs[:-1],
                    tokenize=False,
                    add_generation_prompt=True,
                    enable_thinking=False,
                )
                full_txt = tokenizer.apply_chat_template(
                    msgs,
                    tokenize=False,
                    add_generation_prompt=False,
                    enable_thinking=False,
                )
            except TypeError:
                prompt_txt = tokenizer.apply_chat_template(
                    msgs[:-1], tokenize=False, add_generation_prompt=True
                )
                full_txt = tokenizer.apply_chat_template(
                    msgs, tokenize=False, add_generation_prompt=False
                )

            completion_txt = full_txt[len(prompt_txt):] if full_txt.startswith(prompt_txt) else (msgs[-1]["content"] + (tokenizer.eos_token or ""))
            # Avoid duplicate BOS token when tokenizer re-encodes prompt text
            if bos and prompt_txt.startswith(bos):
                prompt_txt = prompt_txt[len(bos):]
            records.append({"prompt": prompt_txt, "completion": completion_txt})
    return Dataset.from_list(records)


def main():
    parser = argparse.ArgumentParser(description="4-bit QLoRA fine-tuning of Sarvam-M on a single RTX 4090.")
    parser.add_argument("--model", default="sarvamai/sarvam-m", help="Hugging Face model identifier (for example sarvamai/sarvam-m)")
    parser.add_argument("--dataset", default="data/train_qlora_sample.jsonl")
    parser.add_argument("--output-dir", default="outputs/sarvam-m-ethnopharma-lora")
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--max-seq-len", type=int, default=1536)
    parser.add_argument("--grad-accum", type=int, default=16)
    args = parser.parse_args()

    print(f"[INFO] Loading tokenizer and 4-bit NF4 model: {args.model}", flush=True)
    tokenizer = load_tokenizer(args.model)

    ds = load_prompt_completion_dataset(args.dataset, tokenizer)
    print(f"[INFO] Prepared {len(ds)} prompt-completion examples from {args.dataset}", flush=True)

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=torch.bfloat16,
    )

    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        quantization_config=bnb_config,
        device_map="auto",
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
    )
    model.config.use_cache = False
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)

    lora_config = LoraConfig(
        r=16,
        lora_alpha=32,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    )

    total_steps = max(1, math.ceil(len(ds) / args.grad_accum) * args.epochs)
    warmup_steps = max(5, int(total_steps * 0.06))
    print(f"[INFO] Planned optimizer steps: {total_steps} (warmup_steps={warmup_steps})", flush=True)

    cfg_params = inspect.signature(SFTConfig.__init__).parameters
    extra_kwargs = {}
    len_kwarg = "max_length" if "max_length" in cfg_params else "max_seq_length"
    extra_kwargs[len_kwarg] = args.max_seq_len
    if "completion_only_loss" in cfg_params:
        extra_kwargs["completion_only_loss"] = True
    if "warmup_steps" in cfg_params:
        extra_kwargs["warmup_steps"] = warmup_steps
    elif "warmup_ratio" in cfg_params:
        extra_kwargs["warmup_ratio"] = 0.06

    sft_config = SFTConfig(
        output_dir=args.output_dir,
        num_train_epochs=args.epochs,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=args.grad_accum,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        bf16=True,
        logging_steps=5,
        save_strategy="epoch",
        optim="paged_adamw_8bit",
        gradient_checkpointing=True,
        gradient_checkpointing_kwargs={"use_reentrant": False},
        report_to="none",
        **extra_kwargs,
    )

    trainer_params = inspect.signature(SFTTrainer.__init__).parameters
    tok_kwarg = "processing_class" if "processing_class" in trainer_params else "tokenizer"
    trainer = SFTTrainer(
        model=model,
        train_dataset=ds,
        peft_config=lora_config,
        args=sft_config,
        **{tok_kwarg: tokenizer},
    )

    trainer.train()
    trainer.save_model(args.output_dir)
    tokenizer.save_pretrained(args.output_dir)
    print(f"[OK] Saved LoRA adapter to {args.output_dir}", flush=True)


if __name__ == "__main__":
    main()
