from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


StageStatus = Literal["idle", "running", "complete", "error", "paused"]
WorkflowEdgeKind = Literal["normal", "condition", "error", "retry", "rollback", "parallel", "human-approval"]
WorkflowAdapter = Literal["internal", "rest", "websocket", "shell", "kubernetes", "python", "web"]
WorkflowLoopType = Literal["retry", "repair", "optimization", "validation", "rollback", "human-review"]
WorkflowParamValue = str | int | float | bool
PatchScope = Literal["workflow", "loop", "block", "step", "instruction", "param"]
PatchOperation = Literal["add", "update", "remove"]
ExecutionEventKind = Literal[
    "stage-start",
    "stage-complete",
    "info",
    "metric",
    "error",
    "retry",
    "api",
    "agent-prompt",
    "step-start",
    "step-progress",
    "step-complete",
]
SkillSideEffect = Literal["none", "network", "filesystem", "process", "deployment", "gpu", "cost", "external-api"]


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class Position(ApiModel):
    x: int | float
    y: int | float


class WorkflowParamField(ApiModel):
    key: str
    label: str
    type: Literal["select", "number", "toggle", "text", "textarea"]
    options: list[str] | None = None
    min: int | float | None = None
    max: int | float | None = None
    step: int | float | None = None
    unit: str | None = None


class WorkflowBlockDefinition(ApiModel):
    type: str
    label: str
    category: str
    description: str
    adapter: WorkflowAdapter
    inputs: list[str]
    outputs: list[str]
    params: list[WorkflowParamField] = Field(default_factory=list)
    defaultParams: dict[str, WorkflowParamValue] = Field(default_factory=dict)


class WorkflowBlockSpec(ApiModel):
    id: str
    type: str
    label: str | None = None
    description: str | None = None
    adapter: WorkflowAdapter | None = None
    params: dict[str, WorkflowParamValue] | None = None
    position: Position


class WorkflowEdgeSpec(ApiModel):
    id: str
    source: str
    target: str
    kind: WorkflowEdgeKind
    label: str
    condition: str | None = None


class WorkflowLoopPolicy(ApiModel):
    id: str
    type: WorkflowLoopType
    label: str
    scope: Literal["block", "step", "multi-block"]
    entryBlockId: str
    exitBlockId: str
    includedBlockIds: list[str]
    maxIterations: int
    exitCriteria: str
    failureCriteria: str
    agentEditableParams: list[str]
    frozenParams: list[str]
    variationStrategy: str
    rollbackPolicy: str
    humanApprovalRequired: bool | None = None
    sourceEdgeIds: list[str] | None = None


class WorkflowGraph(ApiModel):
    blocks: list[WorkflowBlockSpec]
    edges: list[WorkflowEdgeSpec]
    loops: list[WorkflowLoopPolicy]
    failureBlockId: str
    retryStrategy: str
    expectedOutcome: str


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


class ParamDecision(ApiModel):
    key: str
    value: WorkflowParamValue
    ownership: Literal["user-required", "user-optional", "agent-managed", "system-derived", "expert-only", "dangerous"]
    reason: str


class SkillSafetyPolicy(ApiModel):
    sideEffects: list[SkillSideEffect] = Field(default_factory=list)
    requiresApproval: bool = False
    simulatedByDefault: bool = True
    approvalReason: str | None = None


class SkillDefinition(ApiModel):
    id: str
    name: str
    version: str
    category: str
    description: str
    blockTypes: list[str]
    adapters: list[WorkflowAdapter]
    inputs: list[str]
    outputs: list[str]
    parameterKeys: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    safety: SkillSafetyPolicy = Field(default_factory=SkillSafetyPolicy)
    instructionTemplate: str


class SkillCatalogResponse(ApiModel):
    skills: list[SkillDefinition]


class AgentInstruction(ApiModel):
    id: str
    title: str
    adapter: WorkflowAdapter
    instruction: str
    commandTemplate: str | None = None
    skillId: str | None = None
    skillName: str | None = None
    paramsUsed: list[str]
    checks: list[str]
    failureModes: list[str]
    expectedOutput: str


class AgentStep(ApiModel):
    id: str
    title: str
    purpose: str
    adapter: WorkflowAdapter
    instruction: str
    paramsUsed: list[str]
    expectedOutput: str
    checks: list[str]
    failureModes: list[str]
    editableByDirective: bool
    instructions: list[AgentInstruction]
    skillIds: list[str] = Field(default_factory=list)


class BlockAgentPlan(ApiModel):
    blockId: str
    goal: str
    strategy: str
    assumptions: list[str]
    managedParams: list[ParamDecision]
    steps: list[AgentStep]
    failurePlan: list[str]
    skills: list[str] = Field(default_factory=list)


class ArtifactRef(ApiModel):
    id: str
    kind: str
    name: str
    uri: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    createdAt: str = Field(default_factory=utc_now_iso)


class RetrievalSource(ApiModel):
    url: str
    title: str
    snippet: str
    sourceType: Literal["search-result", "fetched-page", "source-catalog", "package-metadata"]
    score: float = 0
    downloadedBytes: int = 0
    fetchedAt: str = Field(default_factory=utc_now_iso)


class RetrievalKeyInstruction(ApiModel):
    text: str
    sourceUrl: str
    kind: Literal["install", "configure", "serve", "verify", "compatibility", "warning", "general"] = "general"
    confidence: float = 0.5


class RetrievalPackageRequirement(ApiModel):
    name: str
    specifier: str | None = None
    marker: str | None = None
    extras: list[str] = Field(default_factory=list)
    raw: str
    sourceUrl: str


class RetrievalMemoryItem(ApiModel):
    id: str
    query: str
    purpose: str | None = None
    workflowId: str | None = None
    runId: str | None = None
    blockId: str | None = None
    sources: list[RetrievalSource] = Field(default_factory=list)
    keyInstructions: list[RetrievalKeyInstruction] = Field(default_factory=list)
    packageRequirements: list[RetrievalPackageRequirement] = Field(default_factory=list)
    createdAt: str = Field(default_factory=utc_now_iso)


class RetrievalRequest(ApiModel):
    query: str
    url: str | None = None
    purpose: str | None = None
    workflowId: str | None = None
    runId: str | None = None
    blockId: str | None = None
    maxResults: int = Field(default=5, ge=1, le=8)
    maxBytes: int = Field(default=250_000, ge=8_192, le=1_000_000)
    remember: bool = True


class RetrievalResponse(ApiModel):
    query: str
    mode: Literal["search", "fetch"]
    online: bool
    sources: list[RetrievalSource] = Field(default_factory=list)
    keyInstructions: list[RetrievalKeyInstruction] = Field(default_factory=list)
    packageRequirements: list[RetrievalPackageRequirement] = Field(default_factory=list)
    memoryItem: RetrievalMemoryItem | None = None
    warnings: list[str] = Field(default_factory=list)


class ErrorTrace(ApiModel):
    id: str
    message: str
    detail: str
    retryable: bool = True
    code: str | None = None
    metrics: dict[str, str | int | float] = Field(default_factory=dict)


class PlanPatch(ApiModel):
    id: str
    scope: PatchScope
    targetId: str
    operation: PatchOperation
    before: Any = None
    after: Any = None
    reason: str
    requiresApproval: bool = False


class LoopContext(ApiModel):
    loopId: str
    attempt: int
    maxIterations: int
    previousDiffs: list[str] = Field(default_factory=list)


class BlockInput(ApiModel):
    workflowId: str
    runId: str
    block: WorkflowBlockSpec
    upstreamOutputs: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    globalConstraints: dict[str, Any] = Field(default_factory=dict)
    loopContext: LoopContext | None = None


class BlockResult(ApiModel):
    blockId: str
    status: Literal["complete", "error", "paused"]
    outputs: dict[str, Any]
    artifacts: list[ArtifactRef]
    metrics: dict[str, str | int | float]
    errors: list[ErrorTrace]
    patches: list[PlanPatch]
    nextHints: list[str]


class EdgeDataContract(ApiModel):
    edgeId: str
    payloadSchema: dict[str, Any]
    producedArtifacts: list[str]
    consumedArtifacts: list[str]
    metrics: list[str] = Field(default_factory=list)
    errorRefs: list[str] = Field(default_factory=list)


class AdapterCall(ApiModel):
    id: str
    adapter: WorkflowAdapter
    action: str
    simulated: bool
    requiresApproval: bool
    summary: str
    skillId: str | None = None
    skillName: str | None = None
    request: dict[str, Any] = Field(default_factory=dict)
    response: dict[str, Any] = Field(default_factory=dict)


class ExecutionEvent(ApiModel):
    id: str
    runId: str
    stageId: str
    stage: str
    kind: ExecutionEventKind
    attempt: int
    message: str
    detail: str
    timestamp: str = Field(default_factory=utc_now_iso)
    loopId: str | None = None
    diff: str | None = None
    metrics: dict[str, str | int | float] | None = None
    trace: dict[str, Any] | None = None


class StageRuntime(ApiModel):
    status: StageStatus
    attempt: int = 0
    lastMessage: str = "Waiting"


class GlobalRunState(ApiModel):
    runId: str
    workflowId: str
    status: Literal["queued", "running", "complete", "error", "stopped"]
    blockRuntime: dict[str, StageRuntime] = Field(default_factory=dict)
    outputsByBlock: dict[str, dict[str, Any]] = Field(default_factory=dict)
    loopAttempts: dict[str, int] = Field(default_factory=dict)
    branchId: str = "main"
    revision: str = "plan-rev-001"


class PlanWorkflowRequest(ApiModel):
    prompt: str
    branchId: str = "main"
    constraints: dict[str, Any] = Field(default_factory=dict)
    forcedCaseId: str | None = None


class PlanWorkflowResponse(ApiModel):
    workflowId: str
    planner: PlannerResult
    graph: WorkflowGraph
    loops: list[WorkflowLoopPolicy]
    reasoningTrace: list[str]
    revision: str
    edgeContracts: list[EdgeDataContract] = Field(default_factory=list)
    agentTraces: list[dict[str, Any]] = Field(default_factory=list)


class RunCreateRequest(ApiModel):
    workflowId: str | None = None
    prompt: str | None = None
    planner: PlannerResult | None = None
    graph: WorkflowGraph
    branchId: str = "main"
    adapterMode: Literal["local", "remote"] = "local"
    background: bool = False


class RunCreateResponse(ApiModel):
    id: str
    runId: str
    scenarioId: str
    status: Literal["queued", "running", "complete", "error", "stopped"]
    createdAt: str
    eventStreamUrl: str


class PatchBlockRequest(ApiModel):
    params: dict[str, WorkflowParamValue] = Field(default_factory=dict)
    reason: str | None = None
    editedBy: str | None = None


class PatchEdgeRequest(ApiModel):
    kind: WorkflowEdgeKind | None = None
    label: str | None = None
    condition: str | None = None
    reason: str | None = None


class PatchLoopRequest(ApiModel):
    type: WorkflowLoopType | None = None
    maxIterations: int | None = None
    exitCriteria: str | None = None
    failureCriteria: str | None = None
    agentEditableParams: list[str] | None = None
    frozenParams: list[str] | None = None
    variationStrategy: str | None = None
    rollbackPolicy: str | None = None
    humanApprovalRequired: bool | None = None
    reason: str | None = None


class PatchResponse(ApiModel):
    workflowId: str
    targetId: str
    revision: str
    graph: WorkflowGraph
    patches: list[PlanPatch]


class DirectiveCompileRequest(ApiModel):
    text: str
    scope: PatchScope | Literal["loop"] = "workflow"
    targetId: str | None = None
    dryRun: bool = True


class DirectiveCompileResponse(ApiModel):
    workflowId: str
    directiveId: str
    patches: list[PlanPatch]
    requiresApproval: bool
    diffPreview: list[str]
    reasoningTrace: list[str]
    agentTraces: list[dict[str, Any]] = Field(default_factory=list)


class RetryRunRequest(ApiModel):
    blockId: str | None = None
    retryStrategy: str | None = None
    graphDiff: str | None = None


class RetryRunResponse(ApiModel):
    runId: str
    blockId: str
    attempt: int
    accepted: bool
    events: list[ExecutionEvent] = Field(default_factory=list)


class ArtifactListResponse(ApiModel):
    runId: str
    artifacts: list[ArtifactRef]


class AutonomousLocalRunRequest(ApiModel):
    modelId: str = "Qwen/Qwen2.5-0.5B-Instruct"
    modelSource: Literal["huggingface", "modelscope", "local"] = "huggingface"
    localModelPath: str | None = None
    envName: str = "agentic-model-runtime"
    pythonVersion: str = "3.11"
    backend: Literal["vllm"] = "vllm"
    port: int = 8010
    maxModelLen: int = 2048
    gpuMemoryUtilization: float = Field(default=0.75, ge=0.1, le=0.95)
    prompt: str = "Return JSON: {\"ok\": true, \"message\": \"pong\"}."
    dryRun: bool = False
    reuseExistingEnv: bool = True
    installPackages: list[str] = Field(default_factory=list)
    optimizationSteps: int = Field(default=0, ge=0, le=5)
    benchmarkRequests: int = Field(default=3, ge=1, le=10)


class AutonomousLocalStep(ApiModel):
    id: str
    title: str
    status: Literal["planned", "running", "complete", "error", "skipped"]
    command: list[str] = Field(default_factory=list)
    cwd: str | None = None
    simulated: bool
    requiresApproval: bool
    stdoutTail: str | None = None
    stderrTail: str | None = None
    returnCode: int | None = None
    startedAt: str | None = None
    completedAt: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AutonomousLocalRunResponse(ApiModel):
    runId: str
    status: Literal["planned", "running", "complete", "error"]
    executionMode: str
    workspace: str
    steps: list[AutonomousLocalStep]
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    endpoint: str | None = None
    inferenceSample: dict[str, Any] | None = None
    optimizationResults: list[dict[str, Any]] = Field(default_factory=list)
    nextActions: list[str] = Field(default_factory=list)


class ValidationIssue(ApiModel):
    severity: Literal["error", "warning"]
    message: str
    targetId: str | None = None


class ValidationReport(ApiModel):
    valid: bool
    issues: list[ValidationIssue]
