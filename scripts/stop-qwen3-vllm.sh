#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${ROOT_DIR:-/root/workspace/agentic-ai-infra}"
PORT="${QWEN3_PORT:-8001}"
PID_FILE="$ROOT_DIR/logs/qwen3-4b-vllm.pid"

if [[ -f "$PID_FILE" ]]; then
  pid="$(tr -d '[:space:]' < "$PID_FILE" || true)"
  if [[ -n "$pid" ]] && kill -0 "$pid" >/dev/null 2>&1; then
    kill "$pid"
    for _ in $(seq 1 20); do
      if ! kill -0 "$pid" >/dev/null 2>&1; then
        break
      fi
      sleep 0.5
    done
    if kill -0 "$pid" >/dev/null 2>&1; then
      kill -9 "$pid"
    fi
    echo "Stopped Qwen3-4B vLLM PID $pid"
  fi
  rm -f "$PID_FILE"
fi

port_pids="$(ss -ltnp 2>/dev/null | awk -v port=":$PORT" '$4 ~ port {print $NF}' | sed -n 's/.*pid=\([0-9]\+\).*/\1/p' | sort -u || true)"
if [[ -n "$port_pids" ]]; then
  for pid in $port_pids; do
    kill "$pid" >/dev/null 2>&1 || true
    echo "Stopped process on port $PORT PID $pid"
  done
fi
