# Backend Handoff Guide

这份文档用于在另一个对话或另一个开发者手里快速理解当前项目，并继续开发真实后端。

当前项目是一个 Agentic AI Infra 前端原型。它不是普通 workflow 编辑器，而是在前端中表达一个 agentic infra framework 的运行机理：用户给出模糊 goal prompt，planner agent 生成结构化 workflow，用户可以逐层展开 block 内部计划，runner 通过事件流反馈执行状态、错误、retry diff、loop attempt 和 artifacts。

如果要直接启动另一个对话开发后端，可以复制 `docs/backend-goal-prompt.md` 中的 prompt。

## 一句话概览

```text
Goal Prompt
  -> Global Planner Agent
  -> PlannerResult + WorkflowGraph
  -> Level 0 Workflow Runbook
  -> Block-local Agent Runtime
  -> Level 1 Block Agent Plan
  -> Level 2 Step Detail
  -> Level 3 Worker / Critic / Repair / Action Trace
  -> Run Event Stream
  -> Directive / Patch / Retry / Loop Update
```

当前这些过程都由前端 preview 实现。后端开发的核心任务是把 preview planner、preview runner、preview event stream、preview directive compiler 替换成真实服务，同时尽量保持前端类型契约稳定。

## 关键架构边界：全局编排 vs block 内 agent runtime

后端不应设计成一个全局 super-agent 直接处理所有细节。更合理的结构是：

```text
Global Workflow Orchestrator
  - Global Planner
  - Graph Validator
  - Scheduler
  - Global Memory / Run State
  - Edge Data Contract Router
  - Loop Policy Controller
  - Human Approval Policy
  - Event Bus

Block-local Agent Runtime
  - Block Planner Agent
  - Worker Agent
  - Tool / Adapter Router
  - Critic / Verifier Agent
  - Repair Agent
  - Block Memory
  - Artifact Reporter
```

大部分具体 agent 工作发生在单个 block 内。全局层负责 workflow plan、block 拓扑、block 间信息流、全局状态维护、调度、loop policy 和 human gate；block 内部负责具体计划、工具选择、执行、验证、修复、参数调整和产物生成。

单个 block 的运行过程应是：

```text
BlockInput
  -> Block Planner
  -> Worker / Tool Calls
  -> Critic / Verifier
  -> Repair Agent if needed
  -> Artifact Reporter
  -> BlockResult
```

全局 orchestrator 只消费 `BlockResult`，不直接理解每条 shell/python/kubernetes 命令。

```ts
type BlockResult = {
  blockId: string
  status: 'complete' | 'error' | 'paused'
  outputs: Record<string, unknown>
  artifacts: ArtifactRef[]
  metrics: Record<string, string | number>
  errors: ErrorTrace[]
  patches: PlanPatch[]
  nextHints: string[]
}
```

block 间信息流必须使用 typed contract，而不是自然语言散文。例如 Model Download 输出 `localModelPath`、`tokenizerPath`、`configPath`、`checksumManifest`，Model Validate 只消费这些结构化字段。

## 启动项目

在项目根目录运行：

```bash
pnpm install
pnpm dev
```

默认地址：

```text
http://127.0.0.1:5173/
```

测试和构建：

```bash
pnpm test:run
pnpm build
```

## 关键文件

```text
src/App.tsx
  主界面。包含 goal prompt、Plan/Run 按钮、Plan Stack、loop 可视化、inspector、directive 面板。

src/types.ts
  核心数据类型。后端接口应优先对齐这里的 PlannerResult、WorkflowGraph、WorkflowLoopPolicy、ExecutionEvent。

src/services/workflowPlannerPreview.ts
  当前 preview planner。输入 prompt，按关键词选择内置 planner case，返回 WorkflowGraph。

src/services/workflowPreviewApi.ts
  当前 preview backend runner。创建 run、生成 timeline、模拟 retry diff、模拟 event stream。

src/services/workflowBlockPlans.ts
  当前 block 内部 agent plan 生成器。选中 Level 0 block 后，用它生成 Level 1/2/3 展开内容。

src/data/presets.ts
  planner cases、API contracts、block palette、测试案例。

docs/agentic-workflow-abstraction.md
  早期架构设计文档。
```

## 当前前端如何从 Prompt 生成 Level 0

用户在 `Goal prompt` 中输入文本，只会更新 `plannerPrompt` state。

点击 `Plan` 后触发：

```ts
generateWorkflow(plannerPrompt)
```

当前实现调用：

```ts
buildPlannerResult(prompt)
```

`buildPlannerResult` 会：

1. 调用 `selectPlannerCase(prompt)`。
2. 用关键词选择一个内置 case。
3. 调用 `graphForCase(caseId)` 返回 hardcoded `WorkflowGraph`。
4. 返回完整 `PlannerResult`。
5. `App.tsx` 将结果写入 `activePlanner`、`workflowBlocks`、`workflowEdges`。
6. Level 0 用 `FlowRows` 渲染 `sortedBlocks`，同时读取 `graph.loops` 画橙黄色 loop region。

目前关键词路由大致是：

```text
vllm / throughput / tokens/s -> High-throughput vLLM
gguf / llama.cpp / cpu        -> GGUF Fallback
tensorrt / trt               -> TensorRT Rollback
otherwise                    -> Local Chinese 7B
```

未来后端应替换的是 `buildPlannerResult(prompt)` 这一层，使它变成真实接口：

```text
POST /api/workflows/plan
```

## 核心数据模型

### PlannerResult

PlannerResult 是 planner agent 的完整输出。

```ts
type PlannerResult = {
  id: string
  title: string
  prompt: string
  summary: string[]
  constraints: string[]
  recommendations: string[]
  risks: string[]
  branches: string[]
  graph: WorkflowGraph
}
```

### WorkflowGraph

WorkflowGraph 是 Level 0 的主数据结构。

```ts
type WorkflowGraph = {
  blocks: WorkflowBlockSpec[]
  edges: WorkflowEdgeSpec[]
  loops: WorkflowLoopPolicy[]
  failureBlockId: string
  retryStrategy: string
  expectedOutcome: string
}
```

后端需要注意：`loops` 是一等结构，不应该只从 retry edge 里临时推断。

### WorkflowBlockSpec

block 是 workflow 的可执行阶段。

```ts
type WorkflowBlockSpec = {
  id: string
  type: string
  label?: string
  description?: string
  adapter?: 'internal' | 'rest' | 'websocket' | 'shell' | 'kubernetes' | 'python'
  params?: Record<string, string | number | boolean>
  position: { x: number; y: number }
}
```

`type` 会映射到 `workflowBlockDefinitions`，用于补齐 label、description、inputs、outputs、params schema。

### WorkflowEdgeSpec

edge 是 block 间的语义连接。

```ts
type WorkflowEdgeSpec = {
  id: string
  source: string
  target: string
  kind: 'normal' | 'condition' | 'error' | 'retry' | 'rollback' | 'parallel' | 'human-approval'
  label: string
  condition?: string
}
```

未来建议后端扩展 edge data contract：

```ts
type EdgeDataContract = {
  edgeId: string
  payloadSchema: object
  producedArtifacts: string[]
  consumedArtifacts: string[]
  metrics: string[]
  errorRefs: string[]
}
```

### WorkflowLoopPolicy

loop 描述允许怎样循环。它是 plan policy，不是某一次实际 retry。

```ts
type WorkflowLoopPolicy = {
  id: string
  type: 'retry' | 'repair' | 'optimization' | 'validation' | 'rollback' | 'human-review'
  label: string
  scope: 'block' | 'step' | 'multi-block'
  entryBlockId: string
  exitBlockId: string
  includedBlockIds: string[]
  maxIterations: number
  exitCriteria: string
  failureCriteria: string
  agentEditableParams: string[]
  frozenParams: string[]
  variationStrategy: string
  rollbackPolicy: string
  humanApprovalRequired?: boolean
  sourceEdgeIds?: string[]
}
```

前端使用橙黄色粗线框展示 loop。蛇形布局下，同一行内画连续粗框，跨行时用橙色转角连接。

### ExecutionEvent

ExecutionEvent 是 WebSocket event stream 的基本单位。

```ts
type ExecutionEvent = {
  id: string
  runId: string
  stageId: string
  loopId?: string
  stage: string
  kind: 'stage-start' | 'stage-complete' | 'info' | 'metric' | 'error' | 'retry' | 'api'
  attempt: number
  message: string
  detail: string
  timestamp: string
  diff?: string
  metrics?: Record<string, string | number>
}
```

真实后端应尽量让 event 可回放。不要只发自然语言 message，关键字段应结构化。

### BlockInput / BlockResult

后端 runner 在调度 block 时，应把全局状态裁剪为该 block 需要的输入，不要把整个 workflow state 直接塞给 block-local agents。

```ts
type BlockInput = {
  workflowId: string
  runId: string
  block: WorkflowBlockSpec
  upstreamOutputs: Record<string, unknown>
  artifacts: ArtifactRef[]
  globalConstraints: Record<string, unknown>
  loopContext?: {
    loopId: string
    attempt: number
    maxIterations: number
    previousDiffs: string[]
  }
}
```

block-local runtime 完成后返回：

```ts
type BlockResult = {
  blockId: string
  status: 'complete' | 'error' | 'paused'
  outputs: Record<string, unknown>
  artifacts: ArtifactRef[]
  metrics: Record<string, string | number>
  errors: ErrorTrace[]
  patches: PlanPatch[]
  nextHints: string[]
}
```

全局 orchestrator 根据 `BlockResult` 更新 `GlobalRunState`，再按 edge / loop policy 决定下一步。

## 当前 UI 层级和后端含义

### Level 0: Workflow Runbook

展示 `WorkflowGraph.blocks`、`WorkflowGraph.edges`、`WorkflowGraph.loops`。

后端来源：

```text
POST /api/workflows/plan
```

Level 0 是 global planner / orchestrator 的产物。它只应该展示高层能力块、控制边、loop policy 和 block 间 data contract，不应该把 block 内部的每条命令摊到全局画布上。

### Level 1: Block Agent Plan

选中一个 block 后展示该 block 的内部 agent plan。

当前由 `buildBlockAgentPlan(block, blockData, graph, planner)` preview 生成。

Level 1 是 block-local runtime 的入口。后端应在这里暴露该 block 内部的局部 planner 输出，而不是让全局 planner 预先写死所有细节。

未来后端可以有两种方式：

1. plan 接口一次性返回所有 block plans。
2. 用户点开 block 时懒加载：

```text
GET /api/workflows/:workflowId/blocks/:blockId/plan
```

### Level 2: Step Detail

展示 block plan 内某个 step 的 instructions、params、checks、failure modes。

后端应保证每一步可追踪：

```text
step -> instruction -> adapter call -> event -> artifact
```

### Level 3: Instruction / Action Trace

展示具体命令模板、adapter、检查项、失败模式、运行 trace。

Level 3 对应 block-local worker / critic / repair 的执行记录。后端 runner 应在执行时返回：

- adapter call start/end
- shell/python/rest/kubernetes request 摘要
- stdout/stderr 摘要
- artifact refs
- metrics
- error trace
- retry diff

## 后端接口建议

### 1. PlanWorkflow

```http
POST /api/workflows/plan
```

请求：

```json
{
  "prompt": "部署一个本地 7B 模型，兼容 OpenAI API，显存尽量省",
  "branchId": "main",
  "constraints": {
    "hardware": "local",
    "approvalMode": "human-gated"
  }
}
```

响应：

```json
{
  "planner": { "...": "PlannerResult" },
  "graph": {
    "blocks": [],
    "edges": [],
    "loops": []
  },
  "reasoningTrace": [],
  "revision": "plan-rev-001"
}
```

建议新增 `reasoningTrace`，让用户看到 planner 为什么生成这些 blocks、edges、loops。

### 2. CreateWorkflowRun

```http
POST /api/workflows/runs
```

请求：

```json
{
  "workflowId": "wf-001",
  "branchId": "main",
  "graph": {
    "blocks": [],
    "edges": [],
    "loops": []
  },
  "adapterMode": "local | remote"
}
```

响应：

```json
{
  "runId": "run-001",
  "status": "running",
  "createdAt": "2026-06-30T10:00:00.000Z",
  "eventStreamUrl": "/ws/workflows/runs/run-001/events"
}
```

### 3. WorkflowEventStream

```text
WS /ws/workflows/runs/:runId/events
```

消息建议：

```json
{
  "id": "evt-001",
  "runId": "run-001",
  "stageId": "latency-benchmark",
  "loopId": "latency-repair-loop",
  "kind": "retry",
  "attempt": 2,
  "message": "Retry with lower max model length",
  "detail": "p95 latency missed target",
  "diff": "maxModelLength: 32768 -> 16384",
  "metrics": {
    "p95Ms": 412,
    "targetP95Ms": 300
  }
}
```

### 4. PatchBlockParams

```http
PATCH /api/workflows/:workflowId/blocks/:blockId
```

用于用户直接修改 block 参数，或 agent 根据 directive 生成参数 patch。

### 5. PatchEdgeLogic

```http
PATCH /api/workflows/:workflowId/edges/:edgeId
```

用于修改 control flow，例如把普通 edge 改成 condition / retry / rollback。

### 6. PatchLoopPolicy

```http
PATCH /api/workflows/:workflowId/loops/:loopId
```

用于修改 loop 策略。

请求示例：

```json
{
  "maxIterations": 2,
  "frozenParams": ["model", "licenseGate"],
  "agentEditableParams": ["kvCache", "maxModelLength", "concurrency"],
  "reason": "用户要求最多尝试两次，不允许切换模型"
}
```

### 7. CompileDirective

当前前端还没有正式接口，但后端应该提供：

```http
POST /api/workflows/:workflowId/directives/compile
```

输入自然语言 directive，输出结构化 PlanPatch。

```ts
type PlanPatch = {
  id: string
  scope: 'workflow' | 'loop' | 'block' | 'step' | 'instruction' | 'param'
  targetId: string
  operation: 'add' | 'update' | 'remove'
  before: unknown
  after: unknown
  reason: string
  requiresApproval: boolean
}
```

## 后端 agent framework 模块建议

### Global Workflow Orchestrator

职责：

- 接收 `WorkflowGraph`。
- 维护 `GlobalRunState`。
- 按 edge semantics 调度 block。
- 将上游 `BlockResult.outputs` 转换为下游 `BlockInput.upstreamOutputs`。
- 调用 Loop Policy Controller。
- 调用 Human Approval Policy。
- 把全局运行过程写入 Event Bus。

全局 orchestrator 不应该直接生成每个 block 内部的命令，也不应该直接执行 shell/python/kubernetes 细节。

### Global Planner Agent

职责：

- 将 goal prompt 编译成 `PlannerResult`。
- 生成 blocks、edges、loops、constraints、risks、recommendations。
- 输出 planner reasoning trace。
- 定义 block 间 typed data contract。
- 调用 Graph Validator。

### Graph Store

职责：

- 保存 workflow graph revision。
- 保存 branch。
- 保存 PlanPatch。
- 保存 graph validation result。
- 支持 replay 和 diff。

### Block-local Agent Runtime

职责：

- 接收 `BlockInput`。
- 启动该 block 内部的 planner / worker / critic / repair / reporter。
- 返回结构化 `BlockResult`。
- 只暴露 block contract，不把内部细节泄漏成全局 graph。

建议接口：

```ts
interface BlockRuntime {
  plan(input: BlockInput): Promise<BlockAgentPlan>
  execute(input: BlockInput, plan: BlockAgentPlan): AsyncIterable<ExecutionEvent>
  finalize(input: BlockInput): Promise<BlockResult>
}
```

### Block Planner Agent

职责：

- 根据 block type、params、upstream outputs、global constraints 生成 `BlockAgentPlan`。
- 决定该 block 内部 steps、instructions、adapter calls、checks 和 failure modes。
- 标注 agent-managed params 和 user-required params。
- 通过 `SkillRegistry` 按 block type 和 adapter 选择 block-local skill，并写入 `BlockAgentPlan.skills`、`AgentStep.skillIds` 和 `AgentInstruction.skillId`。

### Skill Registry

职责：

- 保存项目内置 block-local skill catalog。
- 描述每个 skill 的 blockTypes、adapters、inputs、outputs、parameterKeys、instructionTemplate 和 safety policy。
- 为 block planner 提供 deterministic skill selection。
- 为 Tool / Adapter Router 提供 approval 和 simulated-by-default 策略输入。
- 通过 `GET /api/skills`、`GET /api/skills/{skillId}`、`GET /api/workflows/{workflowId}/blocks/{blockId}/skills` 对前端暴露 skill catalog。

### Worker Agent

职责：

- 执行 block plan 中的 instructions。
- 调用 Tool / Adapter Router。
- 输出 adapter events、artifacts、metrics。
- 第一阶段使用 safe preview / simulated adapters，不执行破坏性操作。

### Critic / Verifier Agent

职责：

- 检查 block output 是否满足 block contract。
- 检查 metrics 是否满足 gate。
- 生成 pass / fail / repair-needed 决策。
- 将失败原因结构化为 `ErrorTrace`。

### Repair Agent

职责：

- 根据 ErrorTrace、metrics、loopContext 生成局部 repair proposal。
- 输出 `PlanPatch` 或 block-local param diff。
- 尊重 `frozenParams` 和 human approval policy。

### Artifact Reporter

职责：

- 将 logs、reports、scorecards、model refs、replay bundles 写入 Artifact Store。
- Event 中只返回 artifact ref，不直接塞大对象。
- 将关键 artifact 加入 `BlockResult.artifacts`。

### Loop Policy Controller

职责：

- 读取 `WorkflowLoopPolicy`。
- 管理 maxIterations、exitCriteria、failureCriteria。
- 为 block-local runtime 注入 loopContext。
- 决定 retry / repair / optimization / rollback / human-review。
- 每次 loop attempt 必须输出结构化 diff 和 metrics。

### Tool / Adapter Router

建议先实现这些 adapter：

```text
rest        调用 HTTP endpoint，例如模型服务健康检查
python      模拟或执行受控 Python 任务，例如 benchmark / validation
shell       本地命令，默认 simulated 或 read-only，需要权限控制
kubernetes 读取或创建 K8s resource，默认 simulated，需要 human approval gate
preview        继续保留，用于前端测试和 demo
```

### Directive Compiler Agent

职责：

- 将用户 prompt 注入编译成 PlanPatch。
- 支持 workflow / loop / block / step / instruction / param scope。
- 检查是否触碰 frozen params。
- 检查是否需要 human approval。

### Event Bus

职责：

- 将 global orchestrator 和 block-local runtime 的内部过程转换成 WebSocket event stream。
- 保证事件兼容前端 `ExecutionEvent`。
- 支持 run replay。

## Plan Validator 建议

后端在接受或运行 graph 前应该验证：

- 所有 edge source/target 都存在。
- 所有 loop includedBlockIds 都存在。
- loop 必须有 `maxIterations`。
- loop 必须有 `exitCriteria` 和 `failureCriteria`。
- `agentEditableParams` 和 `frozenParams` 不能冲突。
- 每个 block 的 required inputs 必须能由上游 edge/artifact 提供。
- retry/rollback edge 必须有明确 target。
- human approval 覆盖高风险行为，例如生产发布、删除、外部上传、成本增加。
- 并行分支应有汇合或评估 block。

## 推荐开发顺序

### Phase 1: Backend Agent Runtime Skeleton

目标：先搭出后端 agent framework 的边界，而不是只做 API wrapper。

1. 创建 `backend/` FastAPI 项目。
2. 用 Pydantic 对齐 `src/types.ts`。
3. 实现 Global Workflow Orchestrator、Block-local Agent Runtime、Event Bus 的最小接口。
4. 所有 adapter 默认 preview / simulated。

### Phase 2: Planner API Replacement

目标：不改 UI，替换 preview planner。

1. 实现 `POST /api/workflows/plan`。
2. 后端 Global Planner Agent 先复刻当前 preview planner case。
3. 新增 `src/services/backendClient.ts`。
4. 让 `generateWorkflow` 优先调用真实 plan API。
5. 后端不可用时保留 preview fallback。

### Phase 3: Block-local Plan API

目标：让 Level 1/2/3 来自后端 block-local runtime。

1. 实现 `GET /api/workflows/:workflowId/blocks/:blockId/plan`。
2. 后端 Block Planner Agent 先复刻 `workflowBlockPlans.ts`。
3. 返回 `BlockAgentPlan`、steps、instructions、managed params、failure plan。
4. 前端 block 展开时可懒加载该接口。

### Phase 4: Real Run Event Stream

目标：Run 按钮连接后端 orchestrator 和 block-local runtime。

1. 实现 `POST /api/workflows/runs`。
2. 实现 WebSocket event stream。
3. Orchestrator 调度 block-local runtime。
4. 用真实 event 更新 `runtime` 和 `events`。
5. 保持 `ExecutionEvent` schema 和当前前端一致。

### Phase 5: Directive To PlanPatch

目标：让用户 prompt 注入真的改变 workflow / loop / block-local plan。

1. 增加 compile directive API。
2. 输出结构化 PlanPatch。
3. 展示 before/after diff。
4. 用户确认后应用 patch。
5. 更新 graph revision。

### Phase 6: Loop Runtime

目标：让 loop policy 驱动真实 retry / repair / optimization。

1. Orchestrator 读取 `WorkflowLoopPolicy`。
2. Loop Controller 为 block-local runtime 注入 loopContext。
3. Block Repair Agent 每次 attempt 输出 diff。
4. 超过 maxIterations 后执行 failure policy。

### Phase 7: Artifacts And Replay

目标：支持可追溯运行。

1. 保存 logs、metrics、reports。
2. 支持按 runId 回放 event stream。
3. 支持比较两个 branch/run 的参数差异。

## 给下一个对话的简短上下文

可以把下面这段直接复制到新对话：

```text
这是一个 Agentic AI Infra 前端项目，路径为 C:\Users\407407\Desktop\agentic-ai-infra。
技术栈是 React + TypeScript + Vite。
当前没有真实后端，前端用 preview planner 和 preview runner 模拟：
- prompt -> PlannerResult + WorkflowGraph
- WorkflowGraph 包含 blocks、edges、loops
- Level 0 展示蛇形 workflow，并用橙黄色粗线框表示 WorkflowLoopPolicy
- Level 1/2/3 展开 block 内部 agent plan、step、instruction、trace
- Run 按钮通过 workflowPreviewWorkflowApi 生成 ExecutionEvent

重要架构边界：
- 不要把后端设计成一个全局 super-agent。
- Global Workflow Orchestrator 负责全流程 plan、block 拓扑、block 间 typed data contract、全局状态、调度、loop policy、human gate、event bus。
- 大部分具体 agent 工作发生在单个 block 内。
- 每个 block 内部应有 block-local agent runtime：Block Planner、Worker、Tool/Adapter Router、Critic/Verifier、Repair、Artifact Reporter。
- 全局 orchestrator 只消费结构化 BlockResult，然后根据 graph edges、loop policies、global constraints 和 run state 决定下一步。

后端开发应优先对齐 src/types.ts 中的：
- PlannerResult
- WorkflowGraph
- WorkflowBlockSpec
- WorkflowEdgeSpec
- WorkflowLoopPolicy
- ExecutionEvent
- BlockAgentPlan
- AgentStep
- AgentInstruction
- BlockResult / PlanPatch / ArtifactRef 后端需要新增

当前 preview 入口：
- src/services/workflowPlannerPreview.ts: buildPlannerResult
- src/services/workflowPreviewApi.ts: workflowPreviewWorkflowApi
- src/services/workflowBlockPlans.ts: buildBlockAgentPlan

建议先实现：
1. backend/ FastAPI + Pydantic 类型
2. Global Workflow Orchestrator skeleton
3. Block-local Agent Runtime skeleton
4. POST /api/workflows/plan
5. GET /api/workflows/:workflowId/blocks/:blockId/plan
6. POST /api/workflows/runs
7. WS /ws/workflows/runs/:runId/events
8. PATCH /api/workflows/:workflowId/loops/:loopId
9. POST /api/workflows/:workflowId/directives/compile
```

## 当前风险和注意点

- README 中有中文内容，跨终端查看时可能出现编码显示问题。建议统一使用 UTF-8。
- 当前 planner 只是关键词匹配，不是真 agent planning。
- 当前 block plan 是前端 preview 生成，后端可以选择一次性返回或懒加载。
- 当前 event stream 是 setTimeout 模拟，不涉及真实任务调度。
- 当前 loop 可视化已经支持蛇形布局，但 loop policy 的运行语义还需要后端 runner 实现。
- 后端接入时尽量不要让前端直接理解具体 shell/python/k8s 细节，应通过 adapter event 和 artifact ref 抽象。

