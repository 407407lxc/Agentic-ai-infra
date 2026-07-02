# Agentic AI Infra Backend

FastAPI backend for the Agentic AI Infra prototype. This is not a single global super-agent. The global layer owns planning, topology, typed contracts, run state, loop policy, human approval policy, scheduling, event replay, and revisions. Block-local runtime owns block planning, worker/tool routing, verification, repair, memory-shaped outputs, and artifact reporting.

## Run Locally

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

The frontend defaults to `http://127.0.0.1:8000`. You can override it with `VITE_BACKEND_URL`.

## Safety Policy

Phase one is deterministic and approval-gated. The shell, python, and kubernetes adapters never execute real local, Kubernetes, or Python side effects unless the runtime policy explicitly allows that path. The `ToolAdapterRouter` marks simulated adapter calls and sets `requiresApproval` on side-effect-capable actions. Human approval is represented as runtime policy and recorded in the event stream.

## Skill System

The backend has a project-native skill catalog in `app/skills.py`. A skill is not a global agent. It is a block-local capability contract with supported block types, adapters, input/output names, parameter keys, tags, an instruction template, and a `SkillSafetyPolicy`.

At runtime:

```text
Block Planner Agent
  -> selects skills from SkillRegistry by block type and adapter
  -> annotates BlockAgentPlan.steps and instructions with skill IDs

Worker Agent
  -> passes the selected skill into ToolAdapterRouter
  -> adapter call records skillId, skillName, simulated, requiresApproval, and skillSafety
```

Built-in skills cover requirement parsing, hardware probe, model selection, model download, checkpoint validation, format conversion, quantization, runtime selection, endpoint deployment, OpenAI-compatible health/inference, latency/throughput benchmark, quality regression, loop repair, rollback, human approval, and artifact publishing.

Skill APIs:

```text
GET /api/skills
GET /api/skills?blockType=model-download&adapter=python
GET /api/skills/{skillId}
GET /api/workflows/{workflowId}/blocks/{blockId}/skills
```

## Online Retrieval Memory

The backend includes a safe read-only retrieval subsystem in `app/retrieval.py`. It supports bounded public HTTP(S) fetches, source-catalog search for known infrastructure domains such as vLLM, HTML/text extraction, key instruction extraction, and in-memory retention.

Retrieval calls write `RetrievalMemoryItem` records containing sources and `keyInstructions`. The global orchestrator injects compact retrieval memory into later block-local context:

```text
BlockInput.globalConstraints.retrievalMemory
```

This lets later planner, worker, critic, and repair agents adjust commands from previously retrieved instructions without turning the global orchestrator into a super-agent.

APIs:

```text
POST /api/retrieval/query
GET /api/retrieval/memory
GET /api/workflows/{workflowId}/retrieval-memory
```

Network reads are allowed for retrieval skills, but shell, Python, Kubernetes, filesystem writes, deployments, and package/model downloads remain simulated or approval-gated by runtime policy.

## Local Qwen3 Agent Scenario

In WSL, a local Qwen3-4B vLLM server can be used as the agent execution model for a simulated training/deployment run:

```bash
cd /root/workspace/agentic-ai-infra
./scripts/start-qwen3-vllm.sh
/root/miniconda3/envs/qwen3_lora_vllm_agent/bin/python backend/scripts/run_qwen3_agent_scenario.py
```

See `docs/qwen3-agent-simulation.md` for model paths, endpoint, artifacts, and shutdown commands.

## Agent Model Provider

The backend defaults to deterministic agents with the model provider `disabled`. To let agents call a local or cloud model, configure an OpenAI-compatible chat endpoint before starting FastAPI:

```bash
export AGENT_MODEL_PROVIDER=openai_compatible
export AGENT_MODEL_BASE_URL=https://your-provider.example/v1
export AGENT_MODEL_NAME=your-model-name
export AGENT_MODEL_API_KEY=your-api-key
```

Local vLLM uses the same protocol:

```bash
export AGENT_MODEL_PROVIDER=local_vllm
export AGENT_MODEL_BASE_URL=http://127.0.0.1:8001/v1
export AGENT_MODEL_NAME=qwen3-4b-agent
```

Fine-grained switch:

```bash
export AGENT_MODEL_AGENTS=global_planner,block_planner,critic,repair,directive_compiler
```

Supported agent names: `global_planner`, `block_planner`, `worker`, `critic`, `repair`, `artifact_reporter`, `directive_compiler`, or `all`.

Use `AGENT_MODEL_PROVIDER=disabled` to turn model calls off. The model never executes tools directly. It returns JSON suggestions that the runtime validates and merges. Shell, Python, Kubernetes, and side-effect-shaped actions remain simulated/approval-gated by `ToolAdapterRouter`. By default, model critic output cannot introduce a new failure; set `AGENT_MODEL_ALLOW_CRITIC_FAILURES=true` only when you want model-based verifier failures to affect control flow.

## Autonomous Local Deployment Runtime

The backend includes a constrained from-zero local runbook:

```text
conda env -> pip install runtime packages -> model download -> vLLM server -> /v1/models -> chat completion
```

Endpoint:

```text
POST /api/agents/autonomous-local/runs
```

This runtime is also wired into the normal workflow path as the `autonomous-local-deploy` block. A goal prompt such as:

```text
From zero, deploy Qwen3-4B locally with vLLM, run inference, benchmark, and perform three optimization steps.
```

is planned as `qwen3-4b-autonomous-local`:

```text
intent-parser -> hardware-probe -> docs-retrieval -> autonomous-local-deploy -> optimize-loop -> final-report
```

The global orchestrator owns the graph, typed edges, run state, events, and retry policy. The block-local runtime owns the concrete conda, package install, model download, vLLM launch, health check, inference smoke, and bounded optimization steps. The global layer only consumes the structured `BlockResult`.

Default behavior is dry-run/planning only. To grant real local execution permission before starting FastAPI:

```bash
export AGENT_EXECUTION_MODE=autonomous-local
export AGENT_EXECUTION_WORKSPACE=/root/workspace/agentic-ai-runs
export AGENT_CONDA_EXE=/root/miniconda3/bin/conda
```

Example request:

```json
{
  "modelId": "Qwen/Qwen2.5-0.5B-Instruct",
  "modelSource": "huggingface",
  "envName": "agentic-model-runtime",
  "pythonVersion": "3.11",
  "port": 8010,
  "maxModelLen": 2048,
  "dryRun": false,
  "optimizationSteps": 3,
  "benchmarkRequests": 3
}
```

This is not arbitrary shell access. The runtime executes a fixed allowlisted command sequence with `subprocess` argument arrays, bounded working directory, timeouts, and blocked destructive command tokens. Use `dryRun=true` first to inspect the exact commands.

## Runtime Boundary

```text
GlobalWorkflowOrchestrator
  -> schedules blocks from WorkflowGraph
  -> injects typed upstream outputs into BlockInput
  -> consumes only structured BlockResult
  -> asks LoopPolicyController whether retry/repair is allowed
  -> publishes ExecutionEvent records to EventBus

BlockLocalAgentRuntime
  BlockInput
  -> BlockPlannerAgent
  -> WorkerAgent + ToolAdapterRouter
  -> CriticVerifierAgent
  -> RepairAgent if needed
  -> ArtifactReporter
  -> BlockResult
```

## API

- `POST /api/workflows/plan`
- `GET /api/workflows/{workflowId}`
- `POST /api/retrieval/query`
- `GET /api/retrieval/memory`
- `GET /api/workflows/{workflowId}/retrieval-memory`
- `GET /api/skills`
- `GET /api/skills/{skillId}`
- `GET /api/workflows/{workflowId}/blocks/{blockId}/skills`
- `POST /api/workflows/runs`
- `WS /ws/workflows/runs/{runId}/events`
- `GET /api/workflows/{workflowId}/blocks/{blockId}/plan`
- `PATCH /api/workflows/{workflowId}/blocks/{blockId}`
- `PATCH /api/workflows/{workflowId}/edges/{edgeId}`
- `PATCH /api/workflows/{workflowId}/loops/{loopId}`
- `POST /api/workflows/{workflowId}/directives/compile`
- `POST /api/workflows/runs/{runId}/retry`
- `GET /api/workflows/runs/{runId}/artifacts`

## Tests

```bash
cd backend
pytest
```
