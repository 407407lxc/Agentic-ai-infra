# WSL Startup Guide

This project has been copied to the WSL workspace:

```bash
/root/workspace/agentic-ai-infra
```

The Windows-side services that were started earlier were stopped, and the app was successfully started from WSL.

## Environment

- WSL distro: Ubuntu / WSL2
- WSL user used here: `root`
- Conda: `/root/miniconda3`
- Conda env: `agentic-ai-infra`
- Python: `3.12.13`
- Backend deps: installed from `backend/requirements.txt`
- Node for frontend: Node `22.23.1` installed via `n` at `/usr/local/bin/node`
- pnpm: `10.34.4`

Node 20 from the initial conda package was too old for the current `jsdom` dependency chain. Node 22 is used by prepending `/usr/local/bin` to `PATH` in the startup script.

## Start

From WSL:

```bash
cd /root/workspace/agentic-ai-infra
bash scripts/start-wsl.sh
```

URLs:

```text
Frontend: http://127.0.0.1:5173
Backend:  http://127.0.0.1:8000
Health:   http://127.0.0.1:8000/api/health
```

Logs:

```bash
tail -f logs/backend-wsl.log
tail -f logs/frontend-wsl.log
```

## Stop

```bash
cd /root/workspace/agentic-ai-infra
bash scripts/stop-wsl.sh
```

## Local Qwen3-4B Agent Simulation

The simulated training/deployment scenario uses a real local Qwen3-4B model as the planner, critic/repair, and artifact reporter model. Tool, training, Python, shell, and Kubernetes actions remain simulated and approval-gated.

```bash
cd /root/workspace/agentic-ai-infra
./scripts/start-qwen3-vllm.sh
/root/miniconda3/envs/qwen3_lora_vllm_agent/bin/python backend/scripts/run_qwen3_agent_scenario.py
```

Default endpoint:

```text
http://127.0.0.1:8001/v1
```

Stop the model server:

```bash
cd /root/workspace/agentic-ai-infra
./scripts/stop-qwen3-vllm.sh
```

More details: `docs/qwen3-agent-simulation.md`.

## Cloud Or Local Agent Model Provider

By default the FastAPI runtime uses deterministic agents with `AGENT_MODEL_PROVIDER=disabled`. To enable model calls for agents, export an OpenAI-compatible provider before `scripts/start-wsl.sh`:

```bash
cd /root/workspace/agentic-ai-infra
export AGENT_MODEL_PROVIDER=openai_compatible
export AGENT_MODEL_BASE_URL=https://your-provider.example/v1
export AGENT_MODEL_NAME=your-model-name
export AGENT_MODEL_API_KEY=your-api-key
export AGENT_MODEL_AGENTS=global_planner,block_planner,critic,repair,directive_compiler
bash scripts/start-wsl.sh
```

For local Qwen3 via vLLM:

```bash
./scripts/start-qwen3-vllm.sh
export AGENT_MODEL_PROVIDER=local_vllm
export AGENT_MODEL_BASE_URL=http://127.0.0.1:8001/v1
export AGENT_MODEL_NAME=qwen3-4b-agent
bash scripts/start-wsl.sh
```

Use `AGENT_MODEL_PROVIDER=disabled` to disable model calls. Use `AGENT_MODEL_AGENTS=all` or a comma-separated allow-list from:

```text
global_planner, block_planner, worker, critic, repair, artifact_reporter, directive_compiler
```

## Autonomous From-Zero Local Runbook

The backend can be granted permission to run a constrained local deployment runbook:

```text
create conda env -> install runtime packages -> download model -> start vLLM -> health check -> inference smoke test
```

Grant permission by exporting execution variables before backend startup:

```bash
cd /root/workspace/agentic-ai-infra
bash scripts/stop-wsl.sh
export AGENT_EXECUTION_MODE=autonomous-local
export AGENT_EXECUTION_WORKSPACE=/root/workspace/agentic-ai-runs
export AGENT_CONDA_EXE=/root/miniconda3/bin/conda
bash scripts/start-wsl.sh
```

Plan only:

```bash
curl -sS -X POST http://127.0.0.1:8000/api/agents/autonomous-local/runs \
  -H 'Content-Type: application/json' \
  -d '{
    "modelId": "Qwen/Qwen2.5-0.5B-Instruct",
    "modelSource": "huggingface",
    "envName": "agentic-model-runtime",
    "pythonVersion": "3.11",
    "port": 8010,
    "maxModelLen": 2048,
    "dryRun": true
  }'
```

Execute:

```bash
curl -sS -X POST http://127.0.0.1:8000/api/agents/autonomous-local/runs \
  -H 'Content-Type: application/json' \
  -d '{
    "modelId": "Qwen/Qwen2.5-0.5B-Instruct",
    "modelSource": "huggingface",
    "envName": "agentic-model-runtime",
    "pythonVersion": "3.11",
    "port": 8010,
    "maxModelLen": 2048,
    "dryRun": false
  }'
```

The model/agent does not receive arbitrary shell authority. The backend runs a fixed allowlisted runbook and records `run.json` under `AGENT_EXECUTION_WORKSPACE`.

## Recreate Environment

```bash
source /root/miniconda3/etc/profile.d/conda.sh
conda create -y -n agentic-ai-infra python=3.12 nodejs=20
conda activate agentic-ai-infra

cd /root/workspace/agentic-ai-infra/backend
python -m pip install -r requirements.txt
python -m pytest

npm install -g n --force
n 22
export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
npm install -g pnpm@10 --force

cd /root/workspace/agentic-ai-infra
pnpm install --force
pnpm test:run
pnpm build
```

## Verified

These checks passed in WSL:

```bash
cd /root/workspace/agentic-ai-infra/backend
python -m pytest
# 8 passed

cd /root/workspace/agentic-ai-infra
pnpm test:run
# 11 passed

pnpm exec tsc --noEmit
pnpm exec vite build
# build passed
```

Runtime smoke checks from Windows to WSL localhost also passed:

```text
GET  http://127.0.0.1:8000/api/health
POST http://127.0.0.1:8000/api/workflows/plan
GET  http://127.0.0.1:5173/
```

Backend-to-frontend contract smoke:

```bash
cd /root/workspace/agentic-ai-infra/backend
/root/miniconda3/envs/agentic-ai-infra/bin/python scripts/smoke_backend_frontend_flow.py
```

Expected shape:

```text
health=true
runStatus=complete
eventStreamUrl=/ws/workflows/runs/<runId>/events
websocket.events > 0
hasRetryEvent=true
hasMetricEvent=true
```
