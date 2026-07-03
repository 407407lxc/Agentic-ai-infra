#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/root/workspace/agentic-ai-infra}"
CONDA_SH="${CONDA_SH:-/root/miniconda3/etc/profile.d/conda.sh}"
CONDA_ENV="${CONDA_ENV:-agentic-ai-infra}"

mkdir -p "$PROJECT_DIR/logs"

source "$CONDA_SH"
conda activate "$CONDA_ENV"

if [[ -f "$PROJECT_DIR/backend/.env" ]]; then
  set -a
  source "$PROJECT_DIR/backend/.env"
  set +a
fi

export AGENT_EXECUTION_MODE="${AGENT_EXECUTION_MODE:-autonomous-local}"
export AGENT_EXECUTION_WORKSPACE="${AGENT_EXECUTION_WORKSPACE:-$PROJECT_DIR/runs/autonomous-local}"
export AGENT_CONDA_EXE="${AGENT_CONDA_EXE:-/root/miniconda3/bin/conda}"
export AGENT_EXECUTION_MAX_STEP_SECONDS="${AGENT_EXECUTION_MAX_STEP_SECONDS:-1800}"

cd "$PROJECT_DIR/backend"
nohup python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 > "$PROJECT_DIR/logs/backend-wsl.log" 2>&1 &
echo $! > "$PROJECT_DIR/logs/backend-wsl.pid"

cd "$PROJECT_DIR"
export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
setsid -f node "$PROJECT_DIR/node_modules/vite/bin/vite.js" --host 0.0.0.0 --port 5173 > "$PROJECT_DIR/logs/frontend-wsl.log" 2>&1
sleep 0.5
pgrep -x node -a | awk -v target="$PROJECT_DIR/node_modules/vite/bin/vite.js --host 0.0.0.0 --port 5173" 'index($0, target) { print $1; exit }' > "$PROJECT_DIR/logs/frontend-wsl.pid"

echo "Backend PID: $(cat "$PROJECT_DIR/logs/backend-wsl.pid")"
echo "Frontend PID: $(cat "$PROJECT_DIR/logs/frontend-wsl.pid")"
echo "Backend: http://127.0.0.1:8000"
echo "Frontend: http://127.0.0.1:5173"
