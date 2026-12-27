#!/usr/bin/env bash
set -euo pipefail

# Serve Sarvam-M + your EthnoPharma LoRA adapter on an RTX 4090 (24 GB VRAM)
# on port 8001 (OpenAI-compatible /v1/chat/completions endpoint).
# Uses vLLM when compatible with the local CUDA driver, or automatically falls back
# to training/serve_local_4090.py (4-bit BitsAndBytes + PEFT).

BASE_MODEL="${BASE_MODEL:-sarvamai/sarvam-m}"
LORA_PATH="${LORA_PATH:-outputs/sarvam-m-ethnopharma-lora}"
PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"

if "$PYTHON_BIN" -c "import vllm" >/dev/null 2>&1; then
  exec .venv/bin/vllm serve "$BASE_MODEL" \
    --port 8001 \
    --quantization bitsandbytes \
    --load-format bitsandbytes \
    --max-model-len 4096 \
    --gpu-memory-utilization 0.88 \
    --enable-lora \
    --lora-modules ethnopharma="$LORA_PATH"
else
  exec "$PYTHON_BIN" training/serve_local_4090.py \
    --base-model "$BASE_MODEL" \
    --lora-path "$LORA_PATH" \
    --model-alias ethnopharma \
    --port 8001
fi
