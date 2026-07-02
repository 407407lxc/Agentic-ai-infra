# Agentic AI Infra

Agentic AI Infra 是一个前后端一体的 agent workflow 原型。它不是全局 super-agent：全局层负责 plan、block 拓扑、typed data contract、run state、loop policy、event bus 和 replay；单个 block 内部由 block-local agent runtime 负责具体 planner、worker、tool routing、verifier、repair 和 artifact reporting。

## Documentation

- [Architecture README](ARCHITECTURE_README.md): 面向快速理解项目架构、正式执行路径、核心模块和启动方式。
- [Project Deep Dive](docs/project-deep-dive.md): 十分详尽的项目文档，覆盖后端、前端、agent runtime、skills、retrieval、Qwen3-4B workflow、安全边界、测试和故障排查。

## Runtime Boundary

```text
Global Workflow Orchestrator
  -> schedules blocks from WorkflowGraph
  -> injects typed upstream outputs into BlockInput
  -> consumes only structured BlockResult
  -> asks LoopPolicyController whether retry/repair is allowed
  -> publishes ExecutionEvent records to EventBus

Block-local Agent Runtime
  BlockInput
  -> BlockPlannerAgent
  -> WorkerAgent + ToolAdapterRouter
  -> CriticVerifierAgent
  -> RepairAgent if needed
  -> ArtifactReporter
  -> BlockResult
```

## Local Development

Backend:

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Frontend:

```bash
pnpm install
pnpm dev
```

The frontend calls `http://127.0.0.1:8000` by default. Override with `VITE_BACKEND_URL`.

## Agent Model Provider

The backend can run deterministic agents with `AGENT_MODEL_PROVIDER=disabled`, or enrich agent decisions through an OpenAI-compatible local/cloud model:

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

Supported agent scopes: `global_planner`, `block_planner`, `worker`, `critic`, `repair`, `artifact_reporter`, `directive_compiler`, or `all`.

## Safety

The legacy fake-run mode has been removed. External-effect-capable adapters still remain approval-gated:

- `shell`, `python`, and `kubernetes` do not execute real side effects unless an explicit runtime path allows it.
- Side-effect-shaped actions such as download, deploy, start, write, publish, allocate, and release are marked `requiresApproval`.
- Pure control-plane blocks use the `internal` adapter.
- Block-local plans are annotated with a project-native skill catalog. Skills describe capability, supported block types/adapters, IO contracts, safety policy, and instruction templates. The global orchestrator schedules blocks; the block-local runtime selects skills and routes adapter calls.
- The backend includes a read-only online retrieval subsystem. It can search source catalogs, fetch bounded public documentation URLs, extract key setup instructions, and store those instructions as retrieval memory for later block context.

## Main APIs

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

## Key Files

```text
backend/app/planner.py                 Global Planner Agent
backend/app/orchestrator.py            Global Workflow Orchestrator
backend/app/block_runtime.py           Block-local Agent Runtime
backend/app/skills.py                  Built-in skill catalog and selector
backend/app/retrieval.py               Online retrieval and retrieval memory
backend/app/tool_router.py             Tool / Adapter Router
backend/app/loop_controller.py         Loop Policy Controller
backend/app/directive_compiler.py      Directive Compiler Agent
backend/app/event_bus.py               Event Bus
src/App.tsx                            Plan stack and workflow UI
src/types.ts                           Frontend workflow/runtime types
src/services/backendClient.ts          Frontend backend API client
src/services/workflowPlannerPreview.ts Initial preview planner seed
src/services/workflowPreviewApi.ts     Preview runtime helpers
src/services/workflowBlockPlans.ts     Preview block-plan helpers
```

## Tests

Backend:

```bash
cd backend
pytest
```

Frontend:

```bash
pnpm test:run
pnpm build
```
