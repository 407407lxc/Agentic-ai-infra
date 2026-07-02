# Agentic AI Infra Workflow Abstraction

## 1. 核心判断

Agentic AI Infra 的全流程过于复杂，不适合做成一个 opaque harness，也不适合把所有底层步骤和参数直接摊到画布上。

更合理的架构是：

```text
Workflow as control plane
Block-local agent runtime as execution primitive
Agent as planner / diagnoser / patch proposer
Human as checkpoint owner
```

也就是说：

```text
用户和 agent 共同操作的是 workflow
每个 workflow block 背后是 block-local agent runtime
adapter / harness 是 block-local runtime 调用的执行机制
agent 负责规划、解释、诊断、调参建议和局部修复
人负责关键目标、约束、风险和重要参数确认
```

Workflow 是可见、可停、可改、可回放的控制平面；block-local agent runtime 是每个 block 内部可规划、可执行、可验证、可修复的局部执行器。

### 1.1 新的架构对齐

后端不应该是一个全局 super-agent 管完所有细节。更合理的边界是：

```text
Global Workflow Orchestrator
  负责：全流程 plan、block 拓扑、block 间 typed data contract、全局状态、调度、loop policy、human gate、event bus

Block-local Agent Runtime
  负责：单个 block 内的 planner / worker / critic / repair / reporter / adapter 调用
```

也就是说，Level 0 是 global planner / orchestrator 的产物，但大部分具体 agent 工作发生在 Level 1/2/3 的单个 block 内。全局层只消费结构化 `BlockResult`，并根据 graph edges、loop policies、global constraints 和 run state 决定下一步。

单个 block 的内部运行应是：

```text
BlockInput
-> Block Planner
-> Worker / Tool Calls
-> Critic / Verifier
-> Repair Agent if needed
-> Artifact Reporter
-> BlockResult
```

这个边界能避免系统退化成一个难以调试的巨型 harness，也避免把全局 workflow 画布撑成过细的命令 DAG。

## 2. 产品层级

当前产品应采用四层抽象：

```text
1. Workflow Canvas
2. Agent Planner
3. Block Agent Plan
4. Instruction / Action Trace
```

### 2.1 Workflow Canvas

Workflow Canvas 是第一层，是用户看到和编辑的主要界面。

它展示的是高层能力块，而不是所有底层命令：

```text
Understand Goal
-> Prepare Model
-> Optimize Runtime
-> Deploy Endpoint
-> Test & Evaluate
-> Repair / Retry
-> Report
```

Canvas 上的 block 应该是能力抽象，例如：

```text
Prepare Model
Deploy Runtime
Run Latency Benchmark
Quality Evaluation
Optimize Loop
Final Report
```

而不是一上来就展示：

```text
download tokenizer
download config
download safetensors shard
run hash check
derive max_model_len
generate vLLM command
start container
poll /v1/models
...
```

底层复杂度不消失，但默认被收纳在 block 内部。

### 2.2 Agent Planner

Agent Planner 是第二层，负责根据用户模糊需求生成或修改 Workflow Canvas。

例如用户输入：

```text
我想在本机部署一个中文 7B 模型，接口兼容 OpenAI，尽量省显存。
```

Agent Planner 生成：

```text
Local Low-VRAM Chat Deployment

Understand Goal
-> Probe Hardware
-> Select Model
-> Prepare Model
-> Optimize for Memory
-> Deploy OpenAI-compatible Endpoint
-> Run Smoke / API / Latency / Quality Tests
-> Retry or Fallback
-> Final Report
```

Planner 的输出不是文本说明，而是结构化 workflow graph：

```ts
type PlannerResult = {
  summary: string[]
  constraints: string[]
  recommendations: string[]
  risks: string[]
  graph: WorkflowGraph
}
```

### 2.3 Block Agent Plan

第三层不是把 block 展开成更多 canvas block，而是展开该 block 内部 agent 准备怎么做。

例如 `Deploy Runtime` 展开后显示：

```text
Goal:
启动一个 OpenAI-compatible inference endpoint。

Strategy:
优先使用 vLLM；如果显存不足，切换 llama.cpp GGUF fallback。

Assumptions:
- model: Qwen2.5-7B-Instruct
- hardware: RTX 4090 24GB
- quantization: AWQ int4
- target p95 latency: 300ms

Plan:
1. Resolve runtime target
2. Derive launch parameters
3. Check port availability
4. Start service
5. Wait for model load
6. Probe health endpoint
7. Emit EndpointRef
8. If OOM, patch params and retry
```

这个层级让用户理解 agent 的局部计划，但不会把画布变成过细的 DAG。

### 2.4 Instruction / Action Trace

第四层是某个 block plan step 的关键指令、参数来源、检查项和失败处理。

例如展开 `Derive launch parameters`：

```text
Step:
Derive vLLM launch parameters

Instruction:
Generate a launch config from RuntimePlan, HardwareProfile, and ModelArtifact.

Agent-managed params:
- dtype = auto -> bf16
- tensor_parallel_size = 1
- gpu_memory_utilization = 0.88
- max_model_len = 16384
- enable_prefix_caching = true

Command template:
python -m vllm.entrypoints.openai.api_server
  --model {model_path}
  --host 0.0.0.0
  --port {port}
  --dtype {dtype}
  --max-model-len {max_model_len}
  --enable-prefix-caching

Checks:
- port is available
- model architecture is supported
- estimated memory fits current GPU
- OpenAI-compatible route can be exposed

Failure handling:
- OOM -> reduce max_model_len
- port occupied -> choose another port
- unsupported architecture -> switch runtime
```

## 3. Block 抽象原则

一个 block 不应该是命令，也不应该是一张参数表。

它应该是：

```text
面向用户：一个能力
面向 agent：一个可规划的 contract
面向局部运行时：一个 block-local agent runtime
面向执行层：runtime 调用的 adapter / harness
面向调试：一个 telemetry + repair unit
```

推荐模型：

```text
Block = Intent + Contract + AgentPlan + Directives + Telemetry + Repair + Adapter
```

### 3.1 Block 基础结构

```ts
type WorkflowBlock = {
  id: string
  type: string
  title: string
  category: BlockCategory

  intent: BlockIntent
  contract: BlockContract
  params: BlockParams
  agentPlan: BlockAgentPlan
  directives: UserDirective[]
  telemetry: BlockTelemetry
  repair: BlockRepair
  adapter: BlockAdapter
}
```

## 4. Intent

Intent 描述这个 block 想完成什么。

```ts
type BlockIntent = {
  goal: string
  userFacingSummary: string
  successCriteria: string[]
}
```

示例：

```ts
{
  goal: "Deploy an OpenAI-compatible endpoint for the selected model.",
  userFacingSummary: "部署一个可被 OpenAI API client 调用的推理服务。",
  successCriteria: [
    "service process is running",
    "model is loaded",
    "/v1/models returns success",
    "chat completion smoke test passes"
  ]
}
```

## 5. Contract

Contract 描述 block 的输入输出，不应该只用字符串，而应该使用类型化 artifact。

```ts
type BlockContract = {
  inputs: ArtifactPort[]
  outputs: ArtifactPort[]
  requiredArtifacts: ArtifactType[]
  producedArtifacts: ArtifactType[]
}
```

推荐核心 artifact 类型：

```text
UserIntent
ConstraintSet
HardwareProfile
ModelCandidate
ModelFiles
ValidatedCheckpoint
RuntimeArtifact
RuntimePlan
EndpointRef
InferenceResult
SmokeTestReport
ApiCompatibilityReport
LatencyReport
ThroughputReport
QualityReport
ErrorTrace
ConfigDiff
RollbackDecision
FinalReport
ArtifactManifest
```

示例：

```text
Model Download
input: ModelCandidate
output: ModelFiles

Model Validate
input: ModelFiles
output: ValidatedCheckpoint

Deploy Runtime
input: RuntimeArtifact + RuntimePlan
output: EndpointRef

Latency Benchmark
input: EndpointRef
output: LatencyReport
```

## 6. Params

参数必须分层，不应该默认全部暴露。

推荐分组：

```text
Essential
Advanced
Agent-managed
Expert-only
Dangerous
System-derived
```

参数 ownership：

```ts
type ParamOwnership =
  | "user-required"
  | "user-optional"
  | "agent-managed"
  | "system-derived"
  | "expert-only"
  | "dangerous"
```

示例：`Deploy Runtime`

```text
Essential:
- model
- runtime
- deployment target
- API mode
- latency target

Agent-managed:
- dtype
- tensor_parallel_size
- max_model_len
- gpu_memory_utilization
- max_num_batched_tokens
- enable_prefix_caching

Expert-only:
- scheduler delay
- swap space
- CUDA graph settings
- block size

Dangerous:
- public network exposure
- production endpoint overwrite
- paid cloud GPU allocation
```

默认 UI 只展示 Essential。Agent-managed 参数以决策摘要形式展示，例如：

```text
Agent selected:
- max_model_len = 16384 because current VRAM is 24GB
- dtype = bf16 because GPU supports bf16
- prefix cache = enabled because latency target is strict
```

只有出错、调优或用户展开高级视图时，才显示底层参数。

## 7. Agent Plan

Block 展开后看到的是 agent 在该 block 内的局部计划。

```ts
type BlockAgentPlan = {
  goal: string
  strategy: string
  assumptions: string[]
  managedParams: ParamDecision[]
  steps: AgentStep[]
  failurePlan: FailureRule[]
}
```

每一步：

```ts
type AgentStep = {
  id: string
  title: string
  purpose: string
  adapter: "internal" | "shell" | "python" | "docker" | "k8s" | "rest" | "websocket"
  instruction: string
  paramsUsed: string[]
  expectedOutput: string
  checks: string[]
  failureModes: string[]
  editableByDirective: boolean
}
```

示例：

```ts
{
  id: "derive-vllm-params",
  title: "Derive vLLM launch parameters",
  purpose: "Generate a memory-safe launch configuration.",
  adapter: "internal",
  instruction: "Derive runtime parameters from HardwareProfile and RuntimePlan.",
  paramsUsed: [
    "model_path",
    "gpu_memory",
    "target_latency_ms",
    "api_mode"
  ],
  expectedOutput: "LaunchConfig",
  checks: [
    "estimated memory fits GPU",
    "max_model_len is within model context",
    "serving mode supports OpenAI-compatible route"
  ],
  failureModes: [
    "OOM",
    "unsupported architecture",
    "invalid context length"
  ],
  editableByDirective: true
}
```

## 8. User Directive

用户不应该主要靠手动改大量参数，而应该能对 workflow、block 或 step 注入自然语言调整。

为了避免“prompt injection”概念上的混淆，产品里建议叫：

```text
User Directive
Instruction Override
Scoped Prompt
Plan Patch Prompt
```

用户示例：

```text
这个部署块里不要用 Docker，直接本地进程启动。
```

```text
这个 block 的所有 vLLM 参数都优先保守，宁愿慢一点也不要 OOM。
```

```text
不要开放公网端口，只允许 127.0.0.1 本地访问。
```

Directive 不应该被直接拼进执行 prompt，而应该经过 Directive Compiler：

```text
User text
-> parse into structured directive
-> check conflict / risk
-> preview diff
-> apply to block plan
-> regenerate affected steps
```

结构：

```ts
type UserDirective = {
  id: string
  scope: "workflow" | "block" | "step" | "param"
  targetId: string
  text: string
  parsedEffect: DirectiveEffect
  status: "draft" | "applied" | "conflict" | "requires-approval"
  diffPreview: string[]
  createdAt: string
}
```

示例编译结果：

```ts
{
  scope: "block",
  targetId: "deploy-runtime",
  text: "不要用 Docker，直接本地进程启动。",
  parsedEffect: {
    intent: "change_deployment_target",
    constraints: {
      target: "local process",
      forbid: ["Docker", "Docker Compose"]
    },
    affectedSteps: [
      "resolve-runtime-target",
      "start-service"
    ],
    requiresReplan: true
  },
  status: "applied",
  diffPreview: [
    "deployment.target: Docker -> local process",
    "remove step: Pull runtime image",
    "replace step: Start container -> Start local process"
  ]
}
```

## 9. Telemetry

每个 block 必须是可观测的。

```ts
type BlockTelemetry = {
  events: EventSpec[]
  metrics: MetricSpec[]
  logs: LogSpec[]
  artifacts: ArtifactSpec[]
}
```

示例：

```text
Deploy Runtime telemetry:
- event: service_start_requested
- event: model_load_started
- event: health_probe_passed
- metric: model_load_seconds
- metric: gpu_memory_used_gb
- metric: endpoint_ready_latency_ms
- log: runtime stdout
- artifact: launch_config.json
```

运行反馈应该先聚合到高层 block：

```text
Deploy Runtime failed
```

用户展开后再看到：

```text
vLLM failed because max_model_len=32768 exceeded available memory.
Suggested patch:
- max_model_len: 32768 -> 8192
- enable_prefix_caching: true
- fallback: llama.cpp GGUF Q4_K_M
```

## 10. Repair

每个 block 都要内置已知 failure modes 和修复候选。

```ts
type BlockRepair = {
  knownFailureModes: FailureMode[]
  diagnosisPrompts: string[]
  patchCandidates: ParamPatchRule[]
  fallbackBlocks: string[]
}
```

示例：`Deploy Runtime`

```text
Known failures:
- OOM
- CUDA mismatch
- port occupied
- tokenizer load failed
- model architecture unsupported
- health check timeout
- OpenAI schema mismatch

Patch candidates:
OOM:
- reduce max_model_len
- enable quantization
- lower gpu_memory_utilization
- switch to llama.cpp fallback

CUDA mismatch:
- switch container image tag
- use CPU fallback
- require human approval for driver/runtime install

Port occupied:
- choose another port
- stop conflicting service with approval

Schema mismatch:
- change serving mode
- add compatibility proxy
```

Repair 机制让 agent 不只是执行 block，而是知道这个 block 常见怎么坏、坏了怎么修、哪些修复需要人工确认。

## 11. Block-local Runtime / Adapter / Harness

Block-local runtime 是 block 背后的局部 agent 执行环境。Adapter / harness 是这个 runtime 调用的执行方式，不应该直接取代 block 内的 planner、worker、critic、repair 角色。

```ts
type BlockAdapter = {
  kind: "internal" | "shell" | "python" | "docker" | "k8s" | "rest" | "websocket"
  implementation: string
  dryRunSupported: boolean
  requiresApproval: boolean
}
```

示例：

```text
Hardware Probe -> shell / python harness
Model Download -> python harness
Deploy Runtime -> docker / k8s / shell harness
Health Check -> rest harness
Latency Benchmark -> python harness
Final Report -> rest / artifact harness
```

Adapter / harness 只负责局部执行。它不应该隐藏整个 infra 流程，也不应该让全局 orchestrator 直接管理底层命令。

## 12. Human Gate

以下行为默认需要 human gate：

```text
下载超大模型
安装系统依赖
修改驱动 / CUDA
占用 GPU
创建付费云资源
开放公网 endpoint
覆盖生产服务
执行 destructive shell command
发布最终 artifact
```

Human gate 也应该是 workflow 中的一种 edge 或 block：

```text
human-approval edge
Human Approval block
```

## 13. UI 视图建议

每个 block 至少有三种视图：

### Compact View

```text
Deploy Runtime
status: running
```

### Normal View

```text
Deploy Runtime
runtime: vLLM
api: OpenAI-compatible
target: Docker
status: running
```

### Expanded View

```text
Goal
Strategy
Assumptions
Agent-managed params
Plan steps
Connected artifacts
Failure rules
Directive history
Logs and metrics
Raw adapter command
```

## 14. Recommended MVP Block Set

第一版建议覆盖这些核心 block：

```text
Requirement Parser
Hardware Probe
Model Selector
Model Download
Model Validate
Format Convert
Quantize Optimize
Runtime Selector
Service Deploy
Health Check
Inference Call
Smoke Test
API Compatibility Test
Latency Benchmark
Throughput Benchmark
Quality Eval
Optimize Loop
Rollback Policy
Human Approval
Final Report
```

## 15. 总结

这个系统的核心不是把 infra 参数可视化，而是把复杂 infra 流程组织成可理解、可干预、可审计的 agentic workflow。

最终抽象应当是：

```text
Workflow Canvas:
  高层能力块，用户和 agent 共同操作的真相层。

Agent Planner:
  根据模糊目标生成和修改 workflow。

Block Agent Plan:
  展示 agent 在某个 block 内部准备怎么做。

Instruction / Action Trace:
  展示关键指令、参数来源、命令模板、检查项和失败处理。

User Directive:
  用户通过自然语言对 workflow / block / step 做 scoped adjustment。

Block-local Runtime:
  每个 block 背后的 planner / worker / critic / repair / reporter。

Harness / Adapter:
  block-local runtime 调用的局部执行机制。
```

一句话：

```text
用户操作意图和策略，global orchestrator 保持全流程可见，block-local agent runtime 管理复杂参数和局部执行，adapter / harness 只负责受控工具调用。
```

