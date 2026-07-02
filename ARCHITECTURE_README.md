# Agentic AI Infra 架构 README

这份 README 用来快速理解项目架构。更完整的开发和复现说明见：

```text
docs/project-deep-dive.md
```

## 项目一句话

Agentic AI Infra 是一个 agent workflow 系统原型：用户给一个 goal prompt，系统先由全局 planner 生成 workflow graph，再由全局 orchestrator 按 block 拓扑调度执行；每个 block 内部有独立的 block-local agent runtime，负责具体规划、执行、验证、修复和 artifact 汇报。

它不是一个全局 super-agent。

```text
Global layer = plan / graph / contracts / scheduling / loop / event / state
Block-local layer = planner / worker / tool router / verifier / repair / memory / reporter
```

## 核心架构图

```mermaid
flowchart TD
    U["User Goal Prompt"] --> GP["Global Planner Agent"]
    GP --> G["WorkflowGraph<br/>Blocks + Edges + Loops"]
    GP --> C["Typed Edge Contracts"]
    G --> O["Global Workflow Orchestrator"]
    C --> O
    O --> S["GlobalRunState"]
    O --> EB["Event Bus"]
    O --> LP["LoopPolicyController"]
    O --> BI["BlockInput"]
    BI --> BR["Block-local Agent Runtime"]
    BR --> BP["Block Planner Agent"]
    BP --> W["Worker Agent"]
    W --> TR["Tool / Adapter Router"]
    TR --> V["Critic / Verifier Agent"]
    V -->|failed| R["Repair Agent"]
    V -->|passed| AR["Artifact Reporter"]
    R --> W
    AR --> OUT["BlockResult"]
    OUT --> O
    EB --> FE["Frontend Event Stream"]
```

## 核心模块职责与两层 agent 边界

### Global Workflow Orchestrator

负责：

- 全流程 plan。
- block 拓扑。
- block 间 typed data contract。
- GlobalRunState。
- 调度。
- loop policy。
- human approval policy。
- event bus。
- branch / revision / replay 的结构基础。

不负责：

- 直接写每个 block 内的 shell/python/kubernetes 命令。
- 直接决定每个 worker tool call。
- 直接绕过 block verifier。

### Block-local Agent Runtime

负责：

- Block Planner Agent。
- Worker Agent。
- Tool / Adapter Router。
- Critic / Verifier Agent。
- Repair Agent。
- Block Memory。
- Artifact Reporter。

单个 block 的运行链路：

```text
BlockInput
  -> Block Planner
  -> Worker / Tool Calls
  -> Critic / Verifier
  -> Repair if needed
  -> Artifact Reporter
  -> BlockResult
```

## 正式执行路径

前端和测试应走正式 workflow graph：

```text
POST /api/workflows/plan
POST /api/workflows/runs
WS /ws/workflows/runs/{runId}/events
GET /api/workflows/runs/{runId}/artifacts
GET /api/retrieval/memory
```

不要用低层调试入口代替正式 E2E：

```text
POST /api/agents/autonomous-local/runs
```

这个端点只用于 autonomous local runtime 的低层验证。

## Qwen3-4B workflow

Qwen3-4B 正式 graph：

```mermaid
flowchart LR
    A["intent-parser"] --> B["hardware-probe"]
    B --> C["docs-retrieval"]
    C --> D["autonomous-local-deploy"]
    D --> E["optimize-loop"]
    E --> F["final-report"]
    E -. retry .-> D
```

核心 block：

- `docs-retrieval`：在线检索 vLLM/Qwen/CUDA/PyTorch 依赖信息，并写入 retrieval memory。
- `autonomous-local-deploy`：在受控 allowlisted runtime 内创建 conda env、安装依赖、下载或复用模型、启动 vLLM、health check、smoke test、benchmark、优化循环。
- `optimize-loop`：根据 metrics 和 verifier 结果触发优化或 retry。

## 本地模型路径

当前 Qwen3-4B 默认共享模型 cache：

```text
/root/workspace/agentic-ai-infra/runs/autonomous-local/models/Qwen--Qwen3-4B
```

只有目录完整时才能使用本地模型 prompt：

```text
Qwen3-4B 本地已有，
localModelPath=/root/workspace/agentic-ai-infra/runs/autonomous-local/models/Qwen--Qwen3-4B，
跳过下载并用 vLLM 启动，完成 health check、chat completion smoke test、benchmark 和 3 次优化循环。
```

完整性检查：

```bash
cd /root/workspace/agentic-ai-infra
ls -lh runs/autonomous-local/models/Qwen--Qwen3-4B/model-0000*-of-00003.safetensors*
```

必须存在：

```text
model-00001-of-00003.safetensors
model-00002-of-00003.safetensors
model-00003-of-00003.safetensors
```

如果看到：

```text
*.incomplete
```

说明模型未完整下载，不能当成本地已有。

## 后端关键文件

```text
backend/app/main.py                 FastAPI app 和 API 路由
backend/app/models.py               Pydantic 类型契约
backend/app/planner.py              Global Planner Agent
backend/app/presets.py              Planner cases、graphs、contracts
backend/app/validator.py            Graph validator
backend/app/orchestrator.py         Global Workflow Orchestrator
backend/app/block_runtime.py        Block-local Agent Runtime
backend/app/tool_router.py          Tool / Adapter Router
backend/app/loop_controller.py      Loop Policy Controller
backend/app/directive_compiler.py   Directive Compiler Agent
backend/app/event_bus.py            Event Bus
backend/app/llm_provider.py         OpenAI-compatible/local agent model client
backend/app/retrieval.py            Online retrieval 和 memory
backend/app/skills.py               Skill catalog
backend/app/autonomous_local.py     受控本地部署 runtime
```

## 前端关键文件

```text
src/App.tsx                         主界面
src/types.ts                        前端类型契约
src/services/backendClient.ts       后端 API 和 WS client
src/services/workflowPlannerPreview.ts 预览 planner fallback
src/services/workflowPreviewApi.ts  预览 run fallback
src/services/workflowBlockPlans.ts  block plan fallback
src/data/presets.ts                 前端 preset 数据
```

## 启动方式

后端：

```bash
cd /root/workspace/agentic-ai-infra
source /root/miniconda3/etc/profile.d/conda.sh
conda activate agentic-ai-infra

export AGENT_MODEL_PROVIDER=openai_compatible
export AGENT_MODEL_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
export AGENT_MODEL_NAME=deepseek-v4-flash
export AGENT_MODEL_API_KEY=...
export AGENT_MODEL_AGENTS=all

export AGENT_EXECUTION_MODE=autonomous-local
export AGENT_EXECUTION_WORKSPACE=/root/workspace/agentic-ai-infra/runs/autonomous-local
export AGENT_CONDA_EXE=/root/miniconda3/bin/conda
export AGENT_EXECUTION_MAX_STEP_SECONDS=14400

export http_proxy=http://172.27.112.1:7890
export https_proxy=http://172.27.112.1:7890
export NO_PROXY=127.0.0.1,localhost,0.0.0.0,::1

uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

前端：

```bash
cd /root/workspace/agentic-ai-infra
pnpm dev --host 0.0.0.0 --port 5173
```

访问：

```text
http://localhost:5173/
```

## 测试

后端：

```bash
cd /root/workspace/agentic-ai-infra
/root/miniconda3/bin/conda run -n agentic-ai-infra python -m pytest backend/tests -q
```

前端：

```bash
pnpm test:run
pnpm build
```

## 安全边界

当前系统的安全设计：

- 模型调用只返回结构化 JSON，不直接执行工具。
- `shell/python/kubernetes` adapter 都是高风险边界。
- 外部副作用必须标记 `requiresApproval`。
- autonomous local deployment 是固定 allowlisted runbook，不执行任意 LLM 生成命令。
- retrieval 是只读网络访问。
- Qwen3-4B 真实部署必须走 workflow graph，不绕过 orchestrator。

## 当前已知限制

- 长下载没有 step-level heartbeat event。
- ModelScope 大文件下载仍可能慢或中断。
- store/event bus 目前主要是 in-memory。
- human approval queue 还没有完整 UI。
- loop repair 还需要更强的错误分类和自动策略切换。
- 本地模型完整性 verifier 还应进一步前置到 deploy block 开始前。

## 推荐阅读顺序

1. `ARCHITECTURE_README.md`
2. `docs/project-deep-dive.md`
3. `docs/backend-handoff-guide.md`
4. `docs/agentic-workflow-abstraction.md`
5. `backend/app/models.py`
6. `backend/app/orchestrator.py`
7. `backend/app/block_runtime.py`
8. `backend/app/autonomous_local.py`
