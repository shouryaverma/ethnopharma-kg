#!/usr/bin/env python3
"""
Local OpenAI-compatible 4-bit LoRA inference server for fine-tuned Sarvam-M on an RTX 4090.

Serves `/v1/chat/completions` (both streaming Server-Sent Events and non-streaming)
and `/v1/models` on port 8001 using the exact same CUDA 12.8 PyTorch + Transformers +
BitsAndBytes + PEFT stack used for training (~14.6 GB VRAM on RTX 4090).
"""

import argparse
import json
import threading
import time
import uuid
from typing import Any, Iterator

import torch
import uvicorn
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from peft import PeftModel
from pydantic import BaseModel
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig, TextIteratorStreamer

app = FastAPI(title="EthnoPharma Local Sarvam-M LoRA Server", version="1.1.0")

_STATE: dict[str, Any] = {
    "model": None,
    "tokenizer": None,
    "model_alias": "ethnopharma",
    "base_model": "sarvamai/sarvam-m",
    "lock": threading.Lock(),
}


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str = "ethnopharma"
    messages: list[ChatMessage]
    temperature: float = 0.0
    max_tokens: int = 768
    stream: bool = False
    chat_template_kwargs: dict[str, Any] | None = None


def load_lora_engine(base_model: str, lora_path: str, alias: str):
    if not torch.cuda.is_available():
        raise RuntimeError(
            "CUDA GPU is not available in this terminal environment. "
            "Refusing to silently load a 24B model onto CPU (which causes slow generation and timeouts). "
            "Check `nvidia-smi`, `CUDA_VISIBLE_DEVICES`, and `LD_LIBRARY_PATH`."
        )

    gpu_name = torch.cuda.get_device_name(0)
    free_gb, total_gb = (b / (1024 ** 3) for b in torch.cuda.mem_get_info(0))
    print(
        f"[INFO] Using GPU cuda:0 ({gpu_name}, {free_gb:.1f} GB free / {total_gb:.1f} GB total)",
        flush=True,
    )
    if free_gb < 14.5:
        raise RuntimeError(
            f"Insufficient free GPU VRAM on cuda:0 ({free_gb:.1f} GB free; need ~15 GB for 4-bit Sarvam-M). "
            "Close other GPU processes and retry."
        )

    print(f"[INFO] Loading 4-bit NF4 base model onto cuda:0: {base_model}", flush=True)
    try:
        tok = AutoTokenizer.from_pretrained(lora_path, use_fast=True, fix_mistral_regex=True)
    except Exception:
        try:
            tok = AutoTokenizer.from_pretrained(base_model, use_fast=True, fix_mistral_regex=True)
        except TypeError:
            tok = AutoTokenizer.from_pretrained(base_model, use_fast=True)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=torch.bfloat16,
    )
    base = AutoModelForCausalLM.from_pretrained(
        base_model,
        quantization_config=bnb_config,
        device_map={"": 0},
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
    )
    base.config.use_cache = True
    if getattr(base, "generation_config", None) is not None:
        base.generation_config.use_cache = True
    print(f"[INFO] Attaching fine-tuned LoRA adapter from: {lora_path}", flush=True)
    model = PeftModel.from_pretrained(base, lora_path)
    model.config.use_cache = True
    if getattr(model, "generation_config", None) is not None:
        model.generation_config.use_cache = True
    model.eval()
    vram_gb = torch.cuda.memory_allocated(0) / (1024 ** 3)
    _STATE["model"] = model
    _STATE["tokenizer"] = tok
    _STATE["model_alias"] = alias
    _STATE["base_model"] = base_model
    _STATE["device"] = f"cuda:0 ({gpu_name})"
    _STATE["vram_gb"] = round(vram_gb, 2)
    print(f"[OK] Serving '{alias}' ({base_model} + LoRA) on cuda:0 ({vram_gb:.2f} GB VRAM).", flush=True)


def _prepare_generation(req: ChatCompletionRequest):
    tok = _STATE["tokenizer"]
    model = _STATE["model"]
    msgs = [{"role": m.role, "content": m.content} for m in req.messages]
    enable_thinking = False
    if req.chat_template_kwargs and "enable_thinking" in req.chat_template_kwargs:
        enable_thinking = bool(req.chat_template_kwargs["enable_thinking"])

    try:
        prompt_text = tok.apply_chat_template(
            msgs,
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=enable_thinking,
        )
    except TypeError:
        prompt_text = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)

    inputs = tok(prompt_text, return_tensors="pt", add_special_tokens=False).to(model.device)
    gen_kwargs: dict[str, Any] = {
        "max_new_tokens": min(max(req.max_tokens, 16), 2048),
        "pad_token_id": tok.pad_token_id,
        "eos_token_id": tok.eos_token_id,
        "use_cache": True,
        "repetition_penalty": 1.05,
        "do_sample": req.temperature > 0.05,
    }
    if req.temperature > 0.05:
        gen_kwargs["temperature"] = req.temperature
        gen_kwargs["top_p"] = 0.9
    return tok, model, inputs, gen_kwargs


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model": _STATE["model_alias"],
        "base_model": _STATE["base_model"],
        "device": _STATE.get("device", "unknown"),
        "vram_allocated_gb": _STATE.get("vram_gb", 0.0),
    }


@app.get("/v1/models")
def list_models():
    return {
        "object": "list",
        "data": [
            {
                "id": _STATE["model_alias"],
                "object": "model",
                "owned_by": "ethnopharma-local",
            }
        ],
    }


@app.post("/v1/chat/completions")
def chat_completions(req: ChatCompletionRequest):
    tok, model, inputs, gen_kwargs = _prepare_generation(req)
    prompt_len = inputs["input_ids"].shape[1]
    cmpl_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())
    model_name = req.model or _STATE["model_alias"]

    if req.stream:
        streamer = TextIteratorStreamer(
            tok,
            skip_prompt=True,
            skip_special_tokens=True,
            timeout=120.0,
        )

        def _worker():
            with _STATE["lock"], torch.inference_mode():
                try:
                    model.generate(**inputs, **gen_kwargs, streamer=streamer)
                except Exception:
                    streamer.end()

        def _event_stream() -> Iterator[str]:
            thread = threading.Thread(target=_worker, daemon=True)
            thread.start()

            role_chunk = {
                "id": cmpl_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_name,
                "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(role_chunk, ensure_ascii=False)}\n\n"

            for text_piece in streamer:
                if not text_piece:
                    continue
                chunk = {
                    "id": cmpl_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model_name,
                    "choices": [{"index": 0, "delta": {"content": text_piece}, "finish_reason": None}],
                }
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"

            thread.join(timeout=2.0)
            stop_chunk = {
                "id": cmpl_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model_name,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(stop_chunk, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    with _STATE["lock"], torch.inference_mode():
        out_ids = model.generate(**inputs, **gen_kwargs)

    gen_ids = out_ids[0][prompt_len:]
    content = tok.decode(gen_ids, skip_special_tokens=True).strip()

    return {
        "id": cmpl_id,
        "object": "chat.completion",
        "created": created,
        "model": model_name,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": int(prompt_len),
            "completion_tokens": int(len(gen_ids)),
            "total_tokens": int(prompt_len + len(gen_ids)),
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Serve fine-tuned Sarvam-M LoRA on port 8001.")
    parser.add_argument("--base-model", default="sarvamai/sarvam-m")
    parser.add_argument("--lora-path", default="outputs/sarvam-m-ethnopharma-lora")
    parser.add_argument("--model-alias", default="ethnopharma")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()

    load_lora_engine(args.base_model, args.lora_path, args.model_alias)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
