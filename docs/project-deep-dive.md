# Agentic AI Infra 项目详尽文档

本文档面向继续开发、接手维护、复现实验和评审架构的人。它描述的是当前代码实现，而不是理想化蓝图。项目根目录在 WSL 中通常是：

```bash
/root/workspace/agentic-ai-infra
```

Windows 侧对应开发副本通常在：

```text
C:\Users\407407\Desktop\agentic-ai-infra
```

## 1. 项目定位

Agentic AI Infra 是一个前后端一体的 agent workflow 原型。它的目标不是做一个普通 DAG 编辑器，也不是把所有事情塞进一个全局 super-agent，而是把 agentic infra 任务拆成两个层级：

```text
Global Workflow Orchestrator
  负责全局 plan、block 拓扑、typed contract、调度、loop policy、event bus、run state。

Block-local Agent Runtime
  负责单个 block 内部的 planner、worker、tool router、critic/verifier、repair、memory、artifact reporter。
```

核心原则是：

```text
全局层编排信息流和控制流。
block 内部才是主要 agent 工作场。
全局 orchestrator 只消费结构化 BlockResult。
```

这条边界非常重要。如果全局 planner 直接管理每个 block 里的 shell/python/kubernetes 命令，系统会退化成不可解释、不可重放、不可局部修复的大型 harness。当前实现刻意避免这种形态。

## 2. 当前能力总览

当前项目已经具备以下模块：

| 模块 | 状态 | 说明 |
| --- | --- | --- |
| React/Vite 前端 | 已实现 | 展示 planner、workflow graph、block plan、run event、artifact、retrieval memory。 |
| FastAPI 后端 | 已实现 | 提供 plan、run、patch、retry、directive、retrieval、skills、artifact、WS event API。 |
| Global Planner Agent | 已实现 | 根据 prompt 选择 planner case，生成 WorkflowGraph、LoopPolicy、typed edge contracts，并可调用 DeepSeek/OpenAI-compatible 模型增强摘要。 |
| Global Workflow Orchestrator | 已实现 | 创建 run、拓扑调度 block、维护 GlobalRunState、发布 event、调用 LoopPolicyController。 |
| Block-local Agent Runtime | 已实现 | 生成 block plan，选择 skill，调用 worker/tool router，执行 verifier/repair/artifact reporter。 |
| Tool / Adapter Router | 已实现 | 为 internal/rest/websocket/shell/python/kubernetes/web adapter 建立安全边界和 approval 标记。 |
| Loop Policy Controller | 已实现 | 根据 loop policy、retry budget、block result 决定 retry/repair。 |
| Directive Compiler Agent | 已实现 | 把人类 directive 编译成 PlanPatch，并支持 dry-run。 |
| Event Bus | 已实现 | 后端保存 run event，WS 端点可追发历史 event 并持续推送。 |
| Skills 系统 | 已实现 | 内置 skill catalog，block runtime 可按 block type/adapter 选择 skill。 |
| Online Retrieval | 已实现 | 可检索/抓取公开文档，提取关键指令和包依赖，写入 retrieval memory。 |
| Cloud agent model | 已实现 | 支持 OpenAI-compatible provider，例如 DashScope DeepSeek-v4-flash。 |
| Local agent model | 已预留 | 支持 local_vllm OpenAI-compatible endpoint。 |
| Autonomous local deploy | 已实现受控 runbook | 在 allowlisted runtime 内创建 conda env、安装依赖、下载模型、启动 vLLM、smoke test、benchmark、优化循环。 |

## 3. 目录结构

```text
agentic-ai-infra/
  README.md
  ARCHITECTURE_README.md
  docs/
    project-deep-dive.md
    backend-handoff-guide.md
    agentic-workflow-abstraction.md
    backend-goal-prompt.md
    retrieval-memory.md
    skill-system.md
    wsl-startup.md
  backend/
    README.md
    requirements.txt
    app/
      main.py
      models.py
      planner.py
      presets.py
      validator.py
      orchestrator.py
      block_runtime.py
      tool_router.py
      loop_controller.py
      directive_compiler.py
      event_bus.py
      llm_provider.py
      autonomous_local.py
      retrieval.py
      skills.py
      store.py
    tests/
      test_planner_validator.py
      test_orchestrator_api.py
      test_block_runtime.py
      test_loop_directive.py
      test_agent_model_provider.py
      test_autonomous_local.py
      test_retrieval.py
      test_skill_system.py
  src/
    App.tsx
    types.ts
    services/
      backendClient.ts
      workflowPlannerPreview.ts
      workflowPreviewApi.ts
      workflowBlockPlans.ts
    data/
      presets.ts
  scripts/
    start-wsl.sh
    stop-wsl.sh
    start-qwen3-vllm.sh
    stop-qwen3-vllm.sh
  runs/
    real-qwen3-workflow-*/
    autonomous-local/
```

关键文件的职责：

| 文件 | 角色 |
| --- | --- |
| `backend/app/models.py` | 后端 Pydantic 类型，和 `src/types.ts` 对齐。 |
| `backend/app/planner.py` | Global Planner Agent 入口。 |
| `backend/app/presets.py` | planner case、workflow graph、block definitions、edge contracts。 |
| `backend/app/orchestrator.py` | 全局 run 创建、拓扑调度、loop/retry、event、artifact 汇总。 |
| `backend/app/block_runtime.py` | block-local agent runtime 主实现。 |
| `backend/app/autonomous_local.py` | 受控本地模型部署 runbook。 |
| `backend/app/retrieval.py` | 在线检索、页面抓取、关键指令提取、memory。 |
| `backend/app/skills.py` | 内置 skill catalog 与 block skill selection。 |
| `backend/app/llm_provider.py` | DeepSeek/OpenAI-compatible/local vLLM agent model client。 |
| `src/App.tsx` | 前端主 UI。 |
| `src/services/backendClient.ts` | 前端调用后端 API 和 WS 的入口。 |
| `src/types.ts` | 前端类型契约。 |

## 4. 架构原则

### 4.1 不做全局 super-agent

错误形态：

```text
Goal Prompt
  -> One Giant Agent
  -> 直接写 shell 命令
  -> 直接跑下载/部署/测试
  -> 最后吐一个总结
```

这种结构的问题：

- 全局 agent 会掌握过多底层细节。
- 单个步骤失败时难以局部修复。
- block 间 contract 不清晰。
- event、artifact、memory 难以结构化。
- 前端难以展示真实过程。
- 人类 approval 很难插入。

当前项目采用的结构：

```text
Goal Prompt
  -> Global Planner Agent
  -> WorkflowGraph + LoopPolicy + Typed Edge Contracts
  -> Global Workflow Orchestrator
  -> BlockInput
  -> Block-local Agent Runtime
  -> BlockResult
  -> Orchestrator consumes BlockResult
```

### 4.2 全局层只管拓扑、状态和策略

Global Workflow Orchestrator 负责：

- 全流程 plan。
- block 拓扑。
- block 间 typed data contract。
- GlobalRunState。
- 调度。
- loop policy。
- human approval policy。
- event bus。
- branch / revision / replay 的结构基础。

它不应该直接管理：

- 每个 block 内部的 shell 命令。
- 每个 block 内部的 worker tool call。
- 每个 block 内部的 verifier 细节。
- 每个 block 内部的 repair patch 生成逻辑。

### 4.3 block-local runtime 是主要工作场

Block-local Agent Runtime 负责：

- Block Planner Agent。
- Worker Agent。
- Tool / Adapter Router。
- Critic / Verifier Agent。
- Repair Agent。
- Block Memory。
- Artifact Reporter。

单个 block 的执行过程：

```text
BlockInput
  -> Block Planner
  -> Worker / Tool Calls
  -> Critic / Verifier
  -> Repair if needed
  -> Artifact Reporter
  -> BlockResult
```

## 5. 核心数据模型

### 5.1 PlannerResult

`PlannerResult` 是 Global Planner Agent 的主输出。

```python
class PlannerResult(ApiModel):
    id: str
    title: str
    prompt: str
    summary: list[str]
    constraints: list[str]
    recommendations: list[str]
    risks: list[str]
    branches: list[str]
    graph: WorkflowGraph
```

它表达：

- 当前 planner case。
- 用户 prompt。
- global summary。
- constraints。
- risks。
- workflow graph。

### 5.2 WorkflowGraph

```python
class WorkflowGraph(ApiModel):
    blocks: list[WorkflowBlockSpec]
    edges: list[WorkflowEdgeSpec]
    loops: list[WorkflowLoopPolicy]
    failureBlockId: str
    retryStrategy: str
    expectedOutcome: str
```

注意 `loops` 是一等结构，不是从 retry edge 临时推导出来的 UI 装饰。

### 5.3 WorkflowBlockSpec

```python
class WorkflowBlockSpec(ApiModel):
    id: str
    type: str
    label: str | None
    description: str | None
    adapter: WorkflowAdapter | None
    params: dict[str, WorkflowParamValue] | None
    position: Position
```

block 的 `type` 决定 block definition、skill selection、plan template、worker behavior。

### 5.4 EdgeDataContract

edge contract 由 `backend/app/presets.py::edge_contracts` 生成。它把 source block 的输出和 target block 的输入做结构化约束。

使用 typed contract 的意义：

- orchestrator 可以明确上游产物是什么。
- block runtime 不依赖自然语言猜测。
- 前端可以展示 payload schema。
- retry/repair 时可以定位数据断点。

### 5.5 BlockResult

BlockResult 是全局 orchestrator 能理解的最小执行结果。

```python
class BlockResult(ApiModel):
    runId: str
    blockId: str
    attempt: int
    status: Literal["complete", "error", "paused"]
    outputs: dict[str, Any]
    artifacts: list[ArtifactRef]
    metrics: dict[str, str | int | float]
    errors: list[ErrorTrace]
    patches: list[PlanPatch]
    nextHints: list[str]
```

全局层应该消费这个结构，而不是进入 block 内部读命令行细节。

## 6. 后端 API

主要 API：

| API | 说明 |
| --- | --- |
| `GET /api/health` | 健康检查，返回 agent model、execution、skills、retrieval 状态。 |
| `POST /api/workflows/plan` | 根据 prompt 生成 workflow plan。 |
| `GET /api/workflows/{workflowId}` | 读取 workflow graph、revision、patches。 |
| `POST /api/workflows/runs` | 创建并执行 run，支持 `background=true`。 |
| `WS /ws/workflows/runs/{runId}/events` | 订阅 run events，支持历史 event 追发。 |
| `GET /api/workflows/{workflowId}/blocks/{blockId}/plan` | 获取 block-local agent plan。 |
| `PATCH /api/workflows/{workflowId}/blocks/{blockId}` | patch block params。 |
| `PATCH /api/workflows/{workflowId}/edges/{edgeId}` | patch edge kind/label/condition。 |
| `PATCH /api/workflows/{workflowId}/loops/{loopId}` | patch loop policy。 |
| `POST /api/workflows/{workflowId}/directives/compile` | 编译人类 directive 为 PlanPatch。 |
| `POST /api/workflows/runs/{runId}/retry` | 手动 retry 指定 block。 |
| `GET /api/workflows/runs/{runId}/artifacts` | 获取 run artifacts。 |
| `GET /api/skills` | 查询 skill catalog。 |
| `GET /api/skills/{skillId}` | 查询单个 skill。 |
| `GET /api/workflows/{workflowId}/blocks/{blockId}/skills` | 查询某个 block 可用 skills。 |
| `POST /api/retrieval/query` | 在线检索或抓取页面。 |
| `GET /api/retrieval/memory` | 查询 retrieval memory。 |
| `GET /api/workflows/{workflowId}/retrieval-memory` | 查询 workflow 级 retrieval memory。 |

### 6.1 Plan 请求

```json
{
  "prompt": "从零完成 Qwen3-4B 下载、vLLM 部署、推理 smoke test、benchmark 和 3 次优化",
  "branchId": "main",
  "constraints": {
    "level": 3
  }
}
```

响应包含：

- `workflowId`
- `planner`
- `graph`
- `loops`
- `reasoningTrace`
- `revision`
- `edgeContracts`

### 6.2 Run 请求

```json
{
  "workflowId": "qwen3-4b-autonomous-local",
  "prompt": "...",
  "planner": {},
  "graph": {},
  "branchId": "main",
  "adapterMode": "local",
  "background": true
}
```

`background=true` 时，API 会快速返回 runId，真实执行进入 FastAPI background task，前端随后通过 WS 获取 event stream。

### 6.3 Event stream

当前 event kind 包括：

```python
ExecutionEventKind = Literal[
    "stage-start",
    "stage-complete",
    "info",
    "metric",
    "error",
    "retry",
    "api",
]
```

Event stream 用于前端展示：

- block started。
- block complete。
- API boundary。
- adapter boundary。
- agent model provider active。
- metric snapshot。
- retry accepted。
- retry budget exhausted。
- final status。

## 7. Global Planner Agent

实现位置：

```text
backend/app/planner.py
backend/app/presets.py
```

当前 planner 是可预测的 planner case 选择器，并可调用 agent model 做摘要增强。它不是全局 super-agent。

Planner 过程：

```text
PlanWorkflowRequest
  -> select_case(prompt, forcedCaseId)
  -> graph_for_case(case_id)
  -> optional prompt-derived param override
  -> GraphValidator.validate(graph)
  -> optional AgentModelClient.chat_json(global_planner)
  -> edge_contracts(graph)
  -> PlanWorkflowResponse
```

### 7.1 内置 planner case

当前 case：

| case id | 场景 |
| --- | --- |
| `local-7b-low-vram` | 本地中文 7B 低显存部署。 |
| `vllm-throughput` | vLLM 高吞吐部署。 |
| `qwen3-4b-autonomous-local` | Qwen3-4B 从零本地部署、推理、benchmark、优化循环。 |
| `llamacpp-gguf-fallback` | CPU/低显存 GGUF fallback。 |
| `tensorrt-rollback` | TensorRT-LLM rollback/quality gate。 |

### 7.2 Qwen3-4B local model directive

当前 planner 支持 prompt 指令让 `autonomous-local-deploy` 使用本地模型路径。

示例：

```text
Qwen3-4B 本地已有，
localModelPath=/root/workspace/agentic-ai-infra/runs/autonomous-local/models/Qwen--Qwen3-4B，
跳过下载并用 vLLM 启动。
```

planner 会把 block params 改成：

```json
{
  "modelSource": "local",
  "localModelPath": "/root/workspace/agentic-ai-infra/runs/autonomous-local/models/Qwen--Qwen3-4B"
}
```

注意：只有模型目录完整时才能这么用。Qwen3-4B safetensors 目录至少需要：

```text
config.json
model.safetensors.index.json
model-00001-of-00003.safetensors
model-00002-of-00003.safetensors
model-00003-of-00003.safetensors
tokenizer.json
tokenizer_config.json
```

如果存在 `.incomplete` 文件，说明模型还没完整下载，不能视作本地已有。

## 8. Global Workflow Orchestrator

实现位置：

```text
backend/app/orchestrator.py
```

核心职责：

- 创建 run record。
- 初始化 GlobalRunState。
- 拓扑排序 blocks。
- 注入 retrieval memory。
- 执行 block-local runtime。
- 消费 BlockResult。
- 记录 artifacts。
- 发布 events。
- 调用 LoopPolicyController 决定 retry。

典型执行流：

```text
create_run_record
  -> run_to_completion_by_id
  -> _run_blocks
  -> _execute_block
  -> block_runtime.execute
  -> _handle_block_result
  -> loop_controller.decide
  -> retry or continue
  -> final run status
```

### 8.1 Background run

`POST /api/workflows/runs` 支持 `background=true`。这对真实部署很重要，因为模型下载、依赖安装和 vLLM 启动都可能耗时很长。

前端的 `src/services/backendClient.ts` 已经默认发送：

```ts
background: true
```

### 8.2 Retry 行为

当 block verify 失败或 runtime status 为 error：

```text
BlockResult(error)
  -> LoopPolicyController
  -> retry accepted or budget exhausted
  -> orchestrator re-runs target block
```

Qwen3-4B workflow 的 retry loop 覆盖：

```text
autonomous-local-deploy <-> optimize-loop
```

当前 loop policy 能触发重试，但“根据错误自动改变下载器/安装器策略”仍需要继续增强。项目已经补过几个明确策略：

- vLLM 安装使用 `uv --index-strategy unsafe-best-match`。
- remote model 进入 workspace 级共享 cache。
- 新 attempt 可从旧 attempt seed 已完成 shard。
- ModelScope 下载使用 `max_workers=1` 降低并发断连风险。

## 9. Block-local Agent Runtime

实现位置：

```text
backend/app/block_runtime.py
```

### 9.1 内部 agent 角色

| Agent | 职责 |
| --- | --- |
| Block Planner Agent | 根据 BlockInput、block definition、skills、constraints 生成 BlockAgentPlan。 |
| Worker Agent | 执行 block 主任务，调用 adapter/router。 |
| Tool / Adapter Router | 根据 adapter 类型生成安全的 ToolCallRecord。 |
| Critic / Verifier Agent | 验证 outputs、metrics、runtime status、artifact 是否满足条件。 |
| Repair Agent | 根据 ErrorTrace 和 loop policy 提供 patches / next hints。 |
| Block Memory | 使用 upstream outputs、retrieval memory、global constraints。 |
| Artifact Reporter | 把 block outputs、logs、deployment summaries 转成 ArtifactRef。 |

### 9.2 BlockInput

block runtime 接收：

- run id。
- workflow id。
- block spec。
- attempt。
- upstream outputs。
- global constraints。

它不应该自己重新规划整个 workflow。

### 9.3 BlockAgentPlan

每个 block 可展开 Level 1/2/3：

- Level 1：block goal、strategy、assumptions。
- Level 2：agent steps。
- Level 3：instruction/action trace。

这让前端既能展示高级 graph，也能查看局部 agent 执行细节。

## 10. Tool / Adapter Router

实现位置：

```text
backend/app/tool_router.py
```

adapter 类型：

```python
WorkflowAdapter = Literal[
    "internal",
    "rest",
    "websocket",
    "shell",
    "kubernetes",
    "python",
    "web",
]
```

安全原则：

- `internal` 适合纯控制平面操作。
- `web` 用于只读在线检索。
- `shell/python/kubernetes` 默认是危险边界，必须明确 `requiresApproval`。
- 第一版不得执行任意模型生成的破坏性命令。
- `autonomous_local.py` 是 allowlisted runtime，不是通用 shell executor。

## 11. Skills 系统

实现位置：

```text
backend/app/skills.py
```

SkillDefinition 包含：

- id。
- name。
- version。
- category。
- description。
- blockTypes。
- adapters。
- inputs。
- outputs。
- parameterKeys。
- tags。
- safety policy。
- instructionTemplate。

skill 的作用：

- 给 block runtime 一个结构化能力目录。
- 限定哪些 block/adapter 可以使用哪些能力。
- 明确 side effects 和 approval。
- 让前端能展示 block 可用技能。

典型 skill：

- intent parsing。
- hardware probe。
- online docs retrieval。
- autonomous local deployment。
- vLLM serving。
- benchmark。
- report generation。

## 12. Retrieval、Context 和 Memory

实现位置：

```text
backend/app/retrieval.py
```

RetrievalService 是只读检索系统，不执行外部副作用。它可以：

- 搜索 source catalog。
- 退化到 DuckDuckGo HTML。
- 抓取公开页面。
- 提取安装/配置/服务/验证/兼容性/警告指令。
- 提取 package requirements。
- 写入 RetrievalMemoryItem。

### 12.1 RetrievalMemoryItem

```python
class RetrievalMemoryItem(ApiModel):
    id: str
    query: str
    purpose: str | None
    workflowId: str | None
    runId: str | None
    blockId: str | None
    sources: list[RetrievalSource]
    keyInstructions: list[RetrievalKeyInstruction]
    packageRequirements: list[RetrievalPackageRequirement]
```

### 12.2 Context 注入

orchestrator 在执行后续 block 时会把 compact retrieval memory 注入 global constraints：

```text
docs-retrieval
  -> retrieval memory
  -> GlobalRunState / context
  -> autonomous-local-deploy BlockInput
```

这样部署 block 不需要重新猜文档结论。

## 13. Agent Model Provider

实现位置：

```text
backend/app/llm_provider.py
```

支持三种主要方式：

| Provider | 用途 |
| --- | --- |
| `disabled` | 不调用外部模型，使用 deterministic fallback。 |
| `openai_compatible` | 调用云端或兼容 API，例如 DashScope DeepSeek-v4-flash。 |
| `local_vllm` | 调用本地 vLLM OpenAI-compatible endpoint。 |

环境变量：

```bash
export AGENT_MODEL_PROVIDER=openai_compatible
export AGENT_MODEL_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
export AGENT_MODEL_NAME=deepseek-v4-flash
export AGENT_MODEL_API_KEY=...
export AGENT_MODEL_AGENTS=all
export AGENT_MODEL_TIMEOUT_SECONDS=120
```

agent scopes：

```text
global_planner
block_planner
worker
critic
repair
artifact_reporter
directive_compiler
all
```

模型只负责生成结构化 JSON 增强，不直接执行工具。工具执行和安全策略仍由 runtime 控制。

## 14. Autonomous Local Deployment Runtime

实现位置：

```text
backend/app/autonomous_local.py
```

这是当前最接近真实 infra 执行的模块。它不是通用 shell agent，而是受控 allowlisted runbook。

### 14.1 入口请求

```python
class AutonomousLocalRunRequest(ApiModel):
    modelId: str
    modelSource: Literal["huggingface", "modelscope", "local"]
    localModelPath: str | None
    envName: str
    pythonVersion: str
    port: int
    maxModelLen: int
    backend: str
    prompt: str
    dryRun: bool
    reuseExistingEnv: bool
    installPackages: list[str]
    optimizationSteps: int
    benchmarkRequests: int
```

### 14.2 受控步骤

典型步骤：

```text
create-conda-env
upgrade-pip
install-uv
install-pytorch-runtime
install-runtime-packages
download-model
start-vllm
wait-health
inference-smoke
optimization-1
optimization-2
optimization-3
```

### 14.3 安全边界

它只执行固定命令模板：

- `conda create`
- `pip install --upgrade pip`
- `pip install --upgrade uv`
- `uv pip install ... torch`
- `uv pip install ... vllm`
- `modelscope.snapshot_download` 或 `huggingface_hub.snapshot_download`
- `python -m vllm.entrypoints.openai.api_server`
- HTTP health/smoke/optimization requests

不会执行任意 LLM 生成的 shell。

### 14.4 Qwen3-4B 模型缓存

remote 模型默认下载到 workspace 级共享目录：

```text
/root/workspace/agentic-ai-infra/runs/autonomous-local/models/Qwen--Qwen3-4B
```

这样 retry 或新 run 可以复用已完成文件。

旧 attempt 的完成 shard 也会 seed 到共享 cache：

```text
runs/autonomous-local/autolocal-*/models/Qwen--Qwen3-4B
  -> runs/autonomous-local/models/Qwen--Qwen3-4B
```

`.incomplete` 文件不会被 seed。

## 15. Qwen3-4B 正式 workflow

当前正式 Qwen3 workflow：

```text
intent-parser
  -> hardware-probe
  -> docs-retrieval
  -> autonomous-local-deploy
  -> optimize-loop
  -> final-report
```

retry edge：

```text
optimize-loop -> autonomous-local-deploy
```

loop policy：

```text
entryBlockId: autonomous-local-deploy
exitBlockId: optimize-loop
includedBlockIds:
  - autonomous-local-deploy
  - optimize-loop
maxIterations: 3
```

### 15.1 正式 E2E 路径

正确路径是：

```text
POST /api/workflows/plan
POST /api/workflows/runs
WS /ws/workflows/runs/{runId}/events
GET /api/workflows/runs/{runId}/artifacts
GET /api/retrieval/memory
```

不应该直接调用：

```text
POST /api/agents/autonomous-local/runs
```

这个端点用于低层测试，不是正式 workflow graph E2E。

### 15.2 当前实测发现的问题

真实 Qwen3-4B run 暴露过这些问题：

1. WSL 不能访问 Windows `127.0.0.1:7890` 代理。
2. Clash 默认 `allow-lan: false`，导致 WSL 下载慢或连接失败。
3. `uv` 默认 index strategy 会因为 PyTorch index 上出现 `vllm` 名称但无目标版本而拒绝去 PyPI 找 `vllm==0.11.0`。
4. ModelScope 默认下载器在长下载/断连时可能把 `.incomplete` shard 重新开始。
5. 如果模型目录有 `.incomplete`，不能当作本地已有模型。

已补的策略：

- Clash/代理需要监听 `0.0.0.0:7890` 或开启 Allow LAN。
- 后端进程设置 `http_proxy/https_proxy=http://172.27.112.1:7890`。
- vLLM 安装使用 `uv --index-strategy unsafe-best-match`。
- remote 模型进入 workspace 级共享 cache。
- 新 run 可 seed 旧 attempt 的完整 shard。
- ModelScope 下载使用 `max_workers=1`。
- planner 支持 `localModelPath=...` 指令，把 Qwen3 deploy block 切到 `modelSource=local`。

## 16. 前端架构

前端主要文件：

```text
src/App.tsx
src/types.ts
src/services/backendClient.ts
src/services/workflowPlannerPreview.ts
src/services/workflowPreviewApi.ts
src/services/workflowBlockPlans.ts
src/data/presets.ts
```

当前前端有两条能力路径：

1. 后端可用时走真实 backend client。
2. 后端不可用时保留 preview fallback。

前端能力：

- 输入 goal prompt。
- 生成 plan。
- 展示 graph rows。
- 展示 loop region。
- 展示 block inspector。
- 获取 block-local plan。
- 发起 run。
- 订阅 WS events。
- 展示 artifacts。
- 查询 retrieval memory。
- 支持 directive compile / patch / retry。

## 17. 本地启动

### 17.1 WSL 后端

```bash
cd /root/workspace/agentic-ai-infra
source /root/miniconda3/etc/profile.d/conda.sh
conda activate agentic-ai-infra

export AGENT_MODEL_PROVIDER=openai_compatible
export AGENT_MODEL_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
export AGENT_MODEL_NAME=deepseek-v4-flash
export AGENT_MODEL_API_KEY=...
export AGENT_MODEL_AGENTS=all
export AGENT_MODEL_TIMEOUT_SECONDS=120

export AGENT_EXECUTION_MODE=autonomous-local
export AGENT_EXECUTION_WORKSPACE=/root/workspace/agentic-ai-infra/runs/autonomous-local
export AGENT_CONDA_EXE=/root/miniconda3/bin/conda
export AGENT_EXECUTION_MAX_STEP_SECONDS=14400

export http_proxy=http://172.27.112.1:7890
export https_proxy=http://172.27.112.1:7890
export HTTP_PROXY=http://172.27.112.1:7890
export HTTPS_PROXY=http://172.27.112.1:7890
export NO_PROXY=127.0.0.1,localhost,0.0.0.0,::1

uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
```

### 17.2 前端

```bash
cd /root/workspace/agentic-ai-infra
pnpm dev --host 0.0.0.0 --port 5173
```

浏览器：

```text
http://localhost:5173/
```

## 18. WSL 代理说明

Windows Clash 如果只监听：

```text
127.0.0.1:7890
```

WSL NAT 内不能访问。需要 Clash 监听：

```text
0.0.0.0:7890
```

或开启 Allow LAN。

检查：

```powershell
netstat -ano | Select-String ':7890'
```

应看到：

```text
TCP    0.0.0.0:7890    0.0.0.0:0    LISTENING
```

WSL 里测试：

```bash
curl -I -x http://172.27.112.1:7890 https://pypi.org/simple/uv/
curl -I -x http://172.27.112.1:7890 https://download.pytorch.org/whl/cu128/
```

## 19. 测试

后端：

```bash
cd /root/workspace/agentic-ai-infra
/root/miniconda3/bin/conda run -n agentic-ai-infra python -m pytest backend/tests -q
```

常用 targeted tests：

```bash
/root/miniconda3/bin/conda run -n agentic-ai-infra python -m pytest backend/tests/test_planner_validator.py backend/tests/test_autonomous_local.py -q
```

前端：

```bash
pnpm test:run
pnpm build
```

## 20. 复现 Qwen3-4B workflow

### 20.1 从零下载部署

goal prompt：

```text
只给 goal prompt，让 DeepSeek-v4-flash 增强的 agentic-ai-infra 通过正式 workflow graph，
从零完成 Qwen3-4B 下载、vLLM 部署、推理 smoke test、benchmark，以及 3 次 block-local 优化循环，
并把过程事件、上下文、memory、artifact 正常反馈给前端。
```

要求：

- 走 `/api/workflows/plan`。
- 再走 `/api/workflows/runs`。
- 用 WS 观察事件。
- 不直接调用 autonomous local endpoint。

### 20.2 使用本地完整模型

前提：模型目录完整，没有 `.incomplete`。

goal prompt：

```text
Qwen3-4B 本地已有，
localModelPath=/root/workspace/agentic-ai-infra/runs/autonomous-local/models/Qwen--Qwen3-4B，
跳过下载并用 vLLM 启动，完成 health check、chat completion smoke test、benchmark 和 3 次优化循环。
```

检查模型完整性：

```bash
cd /root/workspace/agentic-ai-infra
ls -lh runs/autonomous-local/models/Qwen--Qwen3-4B/model-0000*-of-00003.safetensors*
```

必须看到：

```text
model-00001-of-00003.safetensors
model-00002-of-00003.safetensors
model-00003-of-00003.safetensors
```

不能有：

```text
*.incomplete
```

## 21. 常见问题

### 21.1 为什么总是卡在下载阶段？

常见原因：

- WSL 不能访问 Windows 本地代理。
- Clash 未开启 Allow LAN。
- PyPI/PyTorch/ModelScope 下载慢。
- ModelScope 大 shard 下载中断后重新开始。
- step 级 event 当前只在步骤完成后发布，没有下载进度 heartbeat。

可观测方法：

```bash
ps -eo pid,etime,cmd | grep -E 'snapshot_download|uv pip|vllm'
du -sh runs/autonomous-local/models/Qwen--Qwen3-4B
ls -lh runs/autonomous-local/models/Qwen--Qwen3-4B/*.incomplete
ss -tnp | grep 7890
```

### 21.2 为什么不能直接说本地已有？

因为 vLLM 需要完整模型目录。如果 `model-00002-of-00003.safetensors` 仍是 `.incomplete`，启动会失败。只有完整 shard 都存在时，才能把 `modelSource` 切到 `local`。

### 21.3 为什么不直接手工下载？

测试目标是验证 agentic-ai-infra 的正式 workflow：

```text
Global Planner -> Orchestrator -> Block-local Runtime -> Tool/Adapter -> BlockResult
```

手工下载会绕开被测系统。正确做法是改进 runtime 的下载 adapter，而不是在系统外完成关键步骤。

### 21.4 为什么 backend 还保留 `/api/agents/autonomous-local/runs`？

它是低层测试/调试入口，不是正式 E2E 路径。正式路径必须经过 workflow plan 和 run。

## 22. 已知限制与下一步

已知限制：

- 下载 step 没有实时 progress event，只能通过外部 `du/ls/ps` 观察。
- ModelScope 下载器对断点续传不够理想。
- loop repair 还不能自动把“下载器断点失败”转换成更强下载策略。
- Run state 当前是 in-memory store，服务重启会丢失。
- artifact/retrieval memory 当前主要在进程内维护。
- human approval gate 以 policy/metadata 为主，还没有完整交互式审批队列。

建议下一步：

1. 给 autonomous local runtime 增加 step heartbeat event。
2. 把 model download adapter 改成明确可恢复的下载器。
3. 将 EventBus/Store 持久化到 SQLite 或 Postgres。
4. 增加 per-step cancellation API。
5. 增加 human approval queue。
6. 增加 graph revision replay。
7. 将 retrieval memory 和 block memory 持久化。
8. 前端对 long-running step 展示实时 progress。
9. 对 local model path 做完整性 verifier。
10. 对 loop repair 增加错误分类和自动策略切换。

