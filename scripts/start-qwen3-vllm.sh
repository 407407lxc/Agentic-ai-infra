#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${ROOT_DIR:-/root/workspace/agentic-ai-infra}"
CONDA_ENV="${QWEN3_CONDA_ENV:-/root/miniconda3/envs/qwen3_lora_vllm_agent}"
MODEL_PATH="${QWEN3_MODEL_PATH:-/root/workspace/DFlashQuant/models/qwen3_4b_awq_hf}"
SERVED_MODEL_NAME="${QWEN3_SERVED_MODEL_NAME:-qwen3-4b-agent}"
HOST="${QWEN3_HOST:-0.0.0.0}"
PORT="${QWEN3_PORT:-8001}"
MAX_MODEL_LEN="${QWEN3_MAX_MODEL_LEN:-4096}"
MAX_NUM_SEQS="${QWEN3_MAX_NUM_SEQS:-8}"
GPU_MEMORY_UTILIZATION="${QWEN3_GPU_MEMORY_UTILIZATION:-0.70}"

LOG_DIR="$ROOT_DIR/logs"
PID_FILE="$LOG_DIR/qwen3-4b-vllm.pid"
LOG_FILE="$LOG_DIR/qwen3-4b-vllm.log"
PYTHON="$CONDA_ENV/bin/python"
BASE_URL="http://127.0.0.1:$PORT/v1"

mkdir -p "$LOG_DIR"

if curl -fsS "$BASE_URL/models" >/dev/null 2>&1; then
  echo "Qwen3-4B vLLM server is already ready at $BASE_URL"
  exit 0
fi

if [[ -f "$PID_FILE" ]]; then
  old_pid="$(tr -d '[:space:]' < "$PID_FILE" || true)"
  if [[ -n "$old_pid" ]] && kill -0 "$old_pid" >/dev/null 2>&1; then
    echo "A Qwen3-4B vLLM process is already starting/running with PID $old_pid"
  else
    rm -f "$PID_FILE"
  fi
fi

if [[ ! -x "$PYTHON" ]]; then
  echo "Python not found: $PYTHON" >&2
  exit 1
fi

if [[ ! -d "$MODEL_PATH" ]]; then
  echo "Model path not found: $MODEL_PATH" >&2
  exit 1
fi

if [[ ! -f "$PID_FILE" ]]; then
  : > "$LOG_FILE"
  VLLM_USE_FLASHINFER_SAMPLER="${VLLM_USE_FLASHINFER_SAMPLER:-0}" \
    nohup "$PYTHON" -m vllm.entrypoints.openai.api_server \
      --model "$MODEL_PATH" \
      --served-model-name "$SERVED_MODEL_NAME" \
      --host "$HOST" \
      --port "$PORT" \
      --gpu-memory-utilization "$GPU_MEMORY_UTILIZATION" \
      --max-model-len "$MAX_MODEL_LEN" \
      --max-num-seqs "$MAX_NUM_SEQS" \
      --enforce-eager \
      --trust-remote-code \
      > "$LOG_FILE" 2>&1 &
  echo "$!" > "$PID_FILE"
  echo "Started Qwen3-4B vLLM server PID $(cat "$PID_FILE"); log: $LOG_FILE"
fi

for _ in $(seq 1 180); do
  if curl -fsS "$BASE_URL/models" >/dev/null 2>&1; then
    echo "Qwen3-4B vLLM server is ready at $BASE_URL"
    exit 0
  fi

  pid="$(tr -d '[:space:]' < "$PID_FILE" || true)"
  if [[ -n "$pid" ]] && ! kill -0 "$pid" >/dev/null 2>&1; then
    echo "Qwen3-4B vLLM server exited before readiness. Recent log:" >&2
    tail -n 120 "$LOG_FILE" >&2 || true
    exit 1
  fi

  sleep 1
done

echo "Timed out waiting for Qwen3-4B vLLM readiness. Recent log:" >&2
tail -n 160 "$LOG_FILE" >&2 || true
exit 1
