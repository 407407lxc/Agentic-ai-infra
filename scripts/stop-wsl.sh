#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/root/workspace/agentic-ai-infra}"

for file in "$PROJECT_DIR/logs/backend-wsl.pid" "$PROJECT_DIR/logs/frontend-wsl.pid"; do
  if [ -f "$file" ]; then
    pid="$(cat "$file")"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
    fi
    rm -f "$file"
  fi
done

pkill -f "uvicorn app.main:app --host 0.0.0.0 --port 8000" 2>/dev/null || true
pkill -f "vite.*--host 0.0.0.0 --port 5173" 2>/dev/null || true

echo "Stopped WSL backend/frontend processes for $PROJECT_DIR"
