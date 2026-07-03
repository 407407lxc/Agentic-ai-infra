export type StageId =
  | 'specify'
  | 'decompose'
  | 'data'
  | 'pretrain'
  | 'finetune'
  | 'train'
  | 'inference'
  | 'evaluate'
  | 'optimize'
  | 'release'

export type StageStatus = 'idle' | 'running' | 'complete' | 'error' | 'paused'

export type FieldType = 'select' | 'number' | 'toggle'

export type WorkflowFieldType = FieldType | 'text' | 'textarea'

export type WorkflowBlockCategory =
  | 'intent'
  | 'environment'
  | 'retrieval'
  | 'model'
  | 'download'
  | 'validation'
  | 'conversion'
  | 'optimization'
  | 'runtime'
  | 'deploy'
  | 'inference'
  | 'test'
  | 'evaluation'
  | 'control'
  | 'artifact'

export type WorkflowEdgeKind = 'normal' | 'condition' | 'error' | 'retry' | 'rollback' | 'parallel' | 'human-approval'

export type WorkflowAdapter = 'internal' | 'rest' | 'websocket' | 'shell' | 'kubernetes' | 'python' | 'web'

export type SkillSideEffect = 'none' | 'network' | 'filesystem' | 'process' | 'deployment' | 'gpu' | 'cost' | 'external-api'

export type WorkflowParamValue = string | number | boolean

export type WorkflowParams = Record<string, WorkflowParamValue>

export interface WorkflowParamField {
  key: string
  label: string
  type: WorkflowFieldType
  options?: string[]
  min?: number
  max?: number
  step?: number
  unit?: string
}

export interface WorkflowBlockDefinition {
  type: string
  label: string
  category: WorkflowBlockCategory
  description: string
  adapter: WorkflowAdapter
  inputs: string[]
  outputs: string[]
  params: WorkflowParamField[]
  defaultParams: WorkflowParams
}

export interface WorkflowBlockData extends Record<string, unknown> {
  blockId: string
  blockType: string
  label: string
  category: WorkflowBlockCategory
  description: string
  adapter: WorkflowAdapter
  inputs: string[]
  outputs: string[]
  params: WorkflowParams
  status: StageStatus
  attempt: number
  selected: boolean
  summary: string
}

export interface WorkflowBlockSpec {
  id: string
  type: string
  label?: string
  description?: string
  adapter?: WorkflowAdapter
  params?: WorkflowParams
  position: {
    x: number
    y: number
  }
}

export interface WorkflowEdgeSpec {
  id: string
  source: string
  target: string
  kind: WorkflowEdgeKind
  label: string
  condition?: string
}

export type WorkflowLoopType = 'retry' | 'repair' | 'optimization' | 'validation' | 'rollback' | 'human-review'

export interface WorkflowLoopPolicy {
  id: string
  type: WorkflowLoopType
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

export interface WorkflowGraph {
  blocks: WorkflowBlockSpec[]
  edges: WorkflowEdgeSpec[]
  loops: WorkflowLoopPolicy[]
  failureBlockId: string
  retryStrategy: string
  expectedOutcome: string
}

export interface PlannerCase {
  id: string
  title: string
  subtitle: string
  prompt: string
  accent: string
  intent: string
  expectedOutcome: string
  risk: string
  failureBlockId: string
}

export interface PlannerResult {
  id: string
  title: string
  prompt: string
  summary: string[]
  constraints: string[]
  recommendations: string[]
  risks: string[]
  branches: string[]
  graph: WorkflowGraph
  agentTraces?: AgentPromptTrace[]
}

export interface ParamDecision {
  key: string
  value: WorkflowParamValue
  ownership: 'user-required' | 'user-optional' | 'agent-managed' | 'system-derived' | 'expert-only' | 'dangerous'
  reason: string
}

export interface SkillSafetyPolicy {
  sideEffects: SkillSideEffect[]
  requiresApproval: boolean
  simulatedByDefault: boolean
  approvalReason?: string
}

export interface SkillDefinition {
  id: string
  name: string
  version: string
  category: string
  description: string
  blockTypes: string[]
  adapters: WorkflowAdapter[]
  inputs: string[]
  outputs: string[]
  parameterKeys: string[]
  tags: string[]
  safety: SkillSafetyPolicy
  instructionTemplate: string
}

export interface AgentInstruction {
  id: string
  title: string
  adapter: WorkflowAdapter
  instruction: string
  commandTemplate?: string
  skillId?: string
  skillName?: string
  paramsUsed: string[]
  checks: string[]
  failureModes: string[]
  expectedOutput: string
}

export interface AgentStep {
  id: string
  title: string
  purpose: string
  adapter: WorkflowAdapter
  instruction: string
  paramsUsed: string[]
  expectedOutput: string
  checks: string[]
  failureModes: string[]
  editableByDirective: boolean
  instructions: AgentInstruction[]
  skillIds?: string[]
}

export interface BlockAgentPlan {
  blockId: string
  goal: string
  strategy: string
  assumptions: string[]
  managedParams: ParamDecision[]
  steps: AgentStep[]
  failurePlan: string[]
  skills?: string[]
}

export interface UserDirective {
  id: string
  scope: 'workflow' | 'block' | 'step' | 'instruction' | 'param' | 'loop'
  targetId: string
  text: string
  parsedEffect: string
  status: 'draft' | 'applied' | 'conflict' | 'requires-approval'
  diffPreview: string[]
  createdAt: string
}

export interface ArtifactRef {
  id: string
  kind: string
  name: string
  uri: string
  metadata: Record<string, unknown>
  createdAt: string
}

export interface RetrievalSource {
  url: string
  title: string
  snippet: string
  sourceType: 'search-result' | 'fetched-page' | 'source-catalog' | 'package-metadata'
  score: number
  downloadedBytes: number
  fetchedAt: string
}

export interface RetrievalKeyInstruction {
  text: string
  sourceUrl: string
  kind: 'install' | 'configure' | 'serve' | 'verify' | 'compatibility' | 'warning' | 'general'
  confidence: number
}

export interface RetrievalPackageRequirement {
  name: string
  specifier?: string
  marker?: string
  extras: string[]
  raw: string
  sourceUrl: string
}

export interface RetrievalMemoryItem {
  id: string
  query: string
  purpose?: string
  workflowId?: string
  runId?: string
  blockId?: string
  sources: RetrievalSource[]
  keyInstructions: RetrievalKeyInstruction[]
  packageRequirements: RetrievalPackageRequirement[]
  createdAt: string
}

export interface ErrorTrace {
  id: string
  message: string
  detail: string
  retryable: boolean
  code?: string
  metrics: Record<string, string | number>
}

export interface PlanPatch {
  id: string
  scope: 'workflow' | 'loop' | 'block' | 'step' | 'instruction' | 'param'
  targetId: string
  operation: 'add' | 'update' | 'remove'
  before: unknown
  after: unknown
  reason: string
  requiresApproval: boolean
}

export interface AgentPromptMessage {
  role: 'system' | 'user' | 'assistant' | string
  content: string
}

export interface AgentPromptTrace {
  id: string
  agent: string
  task: string
  provider?: string
  model?: string | null
  baseUrl?: string | null
  temperature?: number
  maxTokens?: number
  payload?: unknown
  schemaHint?: unknown
  messages: AgentPromptMessage[]
  phase: 'request' | 'response' | 'error' | 'skipped' | string
  status?: 'running' | 'complete' | 'error' | 'skipped' | string
  reason?: string
  rawResponse?: string | null
  parsedResponse?: unknown
  error?: string
  runId?: string
  stageId?: string
  stage?: string
  timestamp?: string
}

export interface DirectiveCompileResponse {
  workflowId: string
  directiveId: string
  patches: PlanPatch[]
  requiresApproval: boolean
  diffPreview: string[]
  reasoningTrace: string[]
  agentTraces?: AgentPromptTrace[]
}

export interface StageDefinition {
  id: StageId
  label: string
  shortLabel: string
  layer: string
  purpose: string
  interfaceName: string
  inputs: string[]
  outputs: string[]
  presets: string[]
}

export interface InfraNodeData extends Record<string, unknown> {
  stageId: StageId
  label: string
  layer: string
  summary: string
  status: StageStatus
  attempt: number
  selected: boolean
}

export interface ConfigField {
  section: keyof InfraConfig
  key: string
  label: string
  type: FieldType
  options?: string[]
  min?: number
  max?: number
  step?: number
  unit?: string
}

export interface ConfigSection {
  id: string
  title: string
  description: string
  fields: ConfigField[]
}

export interface InfraConfig {
  orchestration: {
    runtime: string
    planner: string
    toolRouter: string
    maxAgentTurns: number
    enableHumanGate: boolean
  }
  model: {
    baseModel: string
    contextLength: string
    tokenizer: string
    precision: string
    checkpointSource: string
  }
  training: {
    mode: string
    framework: string
    parallelism: string
    gpuProfile: string
    batchSize: number
    sequenceLength: number
    learningRate: number
  }
  finetuning: {
    method: string
    adapterRank: number
    datasetMix: string
    evalGate: string
    safetyPolicy: string
  }
  inference: {
    framework: string
    servingMode: string
    quantization: string
    kvCache: string
    targetLatencyMs: number
    maxThroughputTps: number
  }
  optimization: {
    loops: number
    retryBudget: number
    searchStrategy: string
    metric: string
    regressionPolicy: string
  }
}

export interface Scenario {
  id: string
  title: string
  subtitle: string
  objective: string
  branch: string
  accent: string
  risk: string
  expectedOutcome: string
  failureStage: StageId
  retryStrategy: string
  configPatch: Partial<InfraConfig>
}

export interface ConversationMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  time: string
}

export interface ConversationBranch {
  id: string
  parentId?: string
  title: string
  status: 'active' | 'candidate' | 'archived'
  summary: string
  messages: ConversationMessage[]
}

export interface ApiContract {
  method: 'GET' | 'POST' | 'PATCH' | 'WS'
  path: string
  name: string
  description: string
  request: string
  response: string
}

export interface AppTestCase {
  id: string
  title: string
  scenarioId: string
  assertion: string
  steps: string[]
}

export type ExecutionEventKind =
  | 'stage-start'
  | 'stage-complete'
  | 'info'
  | 'metric'
  | 'error'
  | 'retry'
  | 'api'
  | 'agent-prompt'
  | 'step-start'
  | 'step-progress'
  | 'step-complete'

export interface ExecutionEvent {
  id: string
  runId: string
  stageId: string
  loopId?: string
  stage: string
  kind: ExecutionEventKind
  attempt: number
  message: string
  detail: string
  timestamp: string
  diff?: string
  metrics?: Record<string, string | number>
  trace?: AgentPromptTrace
}

export interface StageRuntime {
  status: StageStatus
  attempt: number
  lastMessage: string
  progressPct?: number
  currentStepId?: string
  currentStepTitle?: string
  steps?: Record<string, StepProgressState>
}

export interface StepProgressState {
  id: string
  title: string
  status: 'idle' | 'running' | 'complete' | 'error' | 'skipped'
  progressPct: number
  message: string
  detail?: string
  updatedAt: string
  metrics?: Record<string, string | number>
}

export interface RunSummary {
  id: string
  scenarioId: string
  createdAt: string
  status: 'queued' | 'running' | 'complete' | 'error' | 'stopped'
}
