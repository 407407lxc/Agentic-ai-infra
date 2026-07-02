# Backend Goal Prompt

下面这段可以直接复制到另一个对话中，用来启动后端开发目标。

```text
目标：为 C:\Users\407407\Desktop\agentic-ai-infra 这个前端项目开发对应后端。后端不仅是 API 服务，还必须包含一个可扩展的 agent framework runtime。核心架构原则是：不要设计成一个全局 super-agent；全局层负责编排和信息流，单个 block 内的 block-local agent runtime 才是大部分具体 agent 工作的主战场。

请先阅读并理解以下文件：
1. README.md
2. docs/backend-handoff-guide.md
3. docs/agentic-workflow-abstraction.md
4. src/types.ts
5. src/App.tsx
6. src/services/workflowPlannerPreview.ts
7. src/services/workflowPreviewApi.ts
8. src/services/workflowBlockPlans.ts
9. src/data/presets.ts

项目背景：
这是一个 Agentic AI Infra 前端。用户在 Goal Prompt 中输入模糊目标，后端 Global Planner Agent 应生成 PlannerResult + WorkflowGraph。WorkflowGraph 包含 blocks、edges、loops。前端 Level 0 展示 workflow，Level 1/2/3 展开单个 block 内部的 agent plan、step、instruction、worker/critic/repair trace。Run 过程需要通过 WebSocket 事件流反馈当前阶段、错误、retry diff、loop attempt、metrics 和 artifacts。

关键架构边界：
1. Global Workflow Orchestrator 负责：
   - 全流程 plan
   - block 拓扑
   - block 间 typed data contract
   - 全局状态 GlobalRunState
   - 调度
   - loop policy
   - human approval policy
   - event bus
   - branch / revision / replay

2. Block-local Agent Runtime 负责：
   - 单个 block 内的 Block Planner Agent
   - Worker Agent
   - Tool / Adapter Router
   - Critic / Verifier Agent
   - Repair Agent
   - Block Memory
   - Artifact Reporter

3. 单个 block 的执行过程应是：
   BlockInput -> Block Planner -> Worker/Tool Calls -> Critic/Verifier -> Repair if needed -> Artifact Reporter -> BlockResult

4. 全局 orchestrator 只消费结构化 BlockResult，并根据 graph edges、loop policies、global constraints 和 run state 决定下一步。不要让全局 planner 直接管理每个 block 内部的所有命令细节。

5. block 间信息流必须使用 typed contract，而不是自然语言散文。例如 Model Download 输出 localModelPath、tokenizerPath、configPath、checksumManifest，Model Validate 只消费这些结构化字段。

后端总体目标：
在 backend/ 目录中实现一个 Python FastAPI 后端，并内置上述 agent framework runtime。第一阶段可以使用 deterministic/preview agents，但架构必须支持未来替换成真实 LLM agent、真实工具调用和真实 infra 执行。

后端必须包含以下模块：

1. Global Planner Agent
   - 输入用户 goal prompt、branch context、constraints。
   - 输出 PlannerResult + WorkflowGraph。
   - 生成 blocks、edges、loops、constraints、risks、recommendations。
   - 生成 planner reasoning trace。
   - 当前阶段可复用前端 preview planner 逻辑，但要封装为后端 agent。

2. Global Workflow Orchestrator
   - 消费 WorkflowGraph。
   - 维护 GlobalRunState。
   - 根据 edges、loops、block results 调度下一个 block。
   - 管理 block 间 typed data contract 和 artifact refs。
   - 调用 Loop Policy Controller 和 Human Approval Policy。
   - 不直接执行 block 内部命令。

3. Block-local Agent Runtime
   - 输入 BlockInput。
   - 启动 Block Planner、Worker、Critic、Repair、Artifact Reporter。
   - 输出 BlockResult。
   - 支持按需生成 BlockAgentPlan。

4. Block Planner Agent
   - 输入单个 WorkflowBlockSpec + BlockInput + WorkflowGraph context。
   - 输出 BlockAgentPlan。
   - 包含 steps、instructions、managed params、failure plan。
   - 支持 Level 1/2/3 的懒加载。

5. Worker Agent
   - 执行 block plan 中的 instructions。
   - 调用 Tool / Adapter Router。
   - 产生 adapter events、metrics、artifact refs。
   - 第一阶段使用 safe preview / simulated execution。

6. Critic / Verifier Agent
   - 检查 block output 是否满足 block contract。
   - 检查 benchmark、quality score、health check、error trace。
   - 判断 pass / fail / repair-needed。

7. Repair Agent
   - 根据 ErrorTrace、metrics、loopContext 生成局部 repair proposal。
   - 输出 PlanPatch 或 block-local param diff。
   - 必须尊重 frozenParams 和 human approval policy。

8. Loop Policy Controller
   - 读取 WorkflowLoopPolicy。
   - 管理 maxIterations、exitCriteria、failureCriteria。
   - 为 block-local runtime 注入 loopContext。
   - 决定 retry / repair / optimization / rollback / human-review。
   - 每次 loop attempt 必须生成结构化 diff 和 metrics。

9. Directive Compiler Agent
   - 输入用户自然语言 directive。
   - 输出 PlanPatch。
   - 支持 workflow / loop / block / step / instruction / param scope。
   - 检查 frozenParams、危险操作和是否需要 human approval。

10. Tool / Adapter Router
   - 抽象 rest / websocket / shell / python / kubernetes / preview adapter。
   - 第一阶段只实现 safe preview adapter 和 read-only/simulated adapters。
   - 所有 adapter call 都必须产生可追踪 event。

11. Event Bus
   - 将 global orchestrator 和 block-local runtime 的执行过程转换成 WebSocket event stream。
   - 事件必须兼容前端 ExecutionEvent。
   - 支持 stage-start、stage-complete、info、metric、error、retry、api。
   - Event 中应包含 runId、stageId、loopId、attempt、diff、metrics。

数据模型要求：
后端必须用 Pydantic 定义并对齐前端 src/types.ts，同时补充后端需要的新类型：
- PlannerResult
- WorkflowGraph
- WorkflowBlockSpec
- WorkflowEdgeSpec
- WorkflowLoopPolicy
- BlockAgentPlan
- AgentStep
- AgentInstruction
- ExecutionEvent
- RunSummary
- BlockInput
- BlockResult
- PlanPatch
- ArtifactRef
- ErrorTrace
- GlobalRunState

API 要求：
实现以下接口：
- POST /api/workflows/plan
- GET /api/workflows/:workflowId
- POST /api/workflows/runs
- WS /ws/workflows/runs/:runId/events
- GET /api/workflows/:workflowId/blocks/:blockId/plan
- PATCH /api/workflows/:workflowId/blocks/:blockId
- PATCH /api/workflows/:workflowId/edges/:edgeId
- PATCH /api/workflows/:workflowId/loops/:loopId
- POST /api/workflows/:workflowId/directives/compile
- POST /api/workflows/runs/:runId/retry
- GET /api/workflows/runs/:runId/artifacts

Plan Validator 要求：
实现 graph validation，至少检查：
- edge source/target 是否存在
- loop includedBlockIds 是否存在
- loop entryBlockId / exitBlockId 是否存在
- loop 是否有 maxIterations、exitCriteria、failureCriteria
- agentEditableParams 和 frozenParams 是否冲突
- retry/rollback edge 是否有明确 target
- human approval 是否覆盖高风险操作
- block required inputs 是否能由上游 outputs/artifacts 提供
- 并行分支是否有 evaluation/join 汇总点
- block-local runtime 返回的 BlockResult 是否满足该 block 的 output contract

前端接入要求：
前端需要最小改动接入后端：
- 新增 src/services/backendClient.ts
- Plan 按钮优先调用 POST /api/workflows/plan
- Run 按钮优先调用 POST /api/workflows/runs + WebSocket
- block 展开时优先调用 GET /api/workflows/:workflowId/blocks/:blockId/plan
- directive 提交时优先调用 POST /api/workflows/:workflowId/directives/compile
- loop 修改时调用 PATCH /api/workflows/:workflowId/loops/:loopId
- 后端不可用时保留当前 preview fallback

安全要求：
- 第一版不得执行真实破坏性 shell/kubernetes/python 操作。
- shell/python/kubernetes adapter 默认 simulated。
- 所有可能产生外部副作用的动作必须标记 requiresApproval。
- human approval gate 必须作为 runtime policy，而不只是 UI 文本。
- 全局 orchestrator 不得绕过 block-local runtime 直接执行工具。

交付要求：
1. 在 backend/ 目录创建 FastAPI 项目。
2. 后端能本地启动，并在文档中写明启动方式。
3. 前端 Plan / Run 可以通过后端 agent runtime 跑通。
4. Level 1/2/3 的 block plan 可以从后端 block-local runtime 获取。
5. 保留 preview fallback。
6. 添加测试，至少覆盖：
   - Global Planner Agent
   - Graph Validator
   - Global Workflow Orchestrator
   - Block-local Agent Runtime
   - Loop Policy Controller
   - Directive Compiler Agent
   - Run event stream schema
   - API contract
7. 更新 README 或新增 backend 文档，说明 agent framework 架构、接口、启动方式和后续开发路线。

请先给出简短实现计划，然后直接开始实现。不要只停留在方案层面。
```

