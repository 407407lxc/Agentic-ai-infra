import type {
  BlockAgentPlan,
  DirectiveCompileResponse,
  ExecutionEvent,
  PlannerResult,
  RetrievalKeyInstruction,
  RetrievalMemoryItem,
  RetrievalPackageRequirement,
  RetrievalSource,
  RunSummary,
  SkillDefinition,
  WorkflowAdapter,
} from '../types'
import type { WorkflowRunRequest } from './workflowPreviewApi'

type BackendRunSummary = RunSummary & {
  runId?: string
  eventStreamUrl?: string
}

interface RetryResponse {
  runId: string
  blockId: string
  attempt: number
  accepted: boolean
  events: ExecutionEvent[]
}

interface CompileDirectiveRequest {
  text: string
  scope: 'workflow' | 'loop' | 'block' | 'step' | 'instruction' | 'param'
  targetId: string
  dryRun?: boolean
}

interface SkillCatalogFilters {
  blockType?: string
  adapter?: WorkflowAdapter
  category?: string
}

interface RetrievalQueryRequest {
  query: string
  url?: string
  purpose?: string
  workflowId?: string
  runId?: string
  blockId?: string
  maxResults?: number
  maxBytes?: number
  remember?: boolean
}

interface RetrievalQueryResponse {
  query: string
  mode: 'search' | 'fetch'
  online: boolean
  sources: RetrievalSource[]
  keyInstructions: RetrievalKeyInstruction[]
  packageRequirements: RetrievalPackageRequirement[]
  memoryItem?: RetrievalMemoryItem
  warnings: string[]
}

const DEFAULT_BACKEND_URL = 'http://127.0.0.1:8000'

function apiBase() {
  return (import.meta.env.VITE_BACKEND_URL as string | undefined)?.replace(/\/$/, '') ?? DEFAULT_BACKEND_URL
}

function wsBase() {
  return apiBase().replace(/^http/, 'ws')
}

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase()}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...init?.headers,
    },
  })
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`
    try {
      const payload = (await response.clone().json()) as { detail?: unknown }
      if (typeof payload.detail === 'string' && payload.detail.trim()) {
        detail = payload.detail
      }
    } catch {
      const text = await response.text().catch(() => '')
      if (text.trim()) detail = text.trim()
    }
    throw new Error(`Backend request failed: ${detail}`)
  }
  return response.json() as Promise<T>
}

export async function planWorkflowWithBackend(prompt: string, branchId: string, forcedCaseId?: string): Promise<PlannerResult> {
  const response = await fetchJson<{ planner: PlannerResult; agentTraces?: PlannerResult['agentTraces'] }>('/api/workflows/plan', {
    method: 'POST',
    body: JSON.stringify({ prompt, branchId, forcedCaseId }),
  })
  return { ...response.planner, agentTraces: response.agentTraces ?? response.planner.agentTraces ?? [] }
}

export async function fetchBlockAgentPlan(workflowId: string, blockId: string): Promise<BlockAgentPlan> {
  return fetchJson<BlockAgentPlan>(`/api/workflows/${workflowId}/blocks/${blockId}/plan`)
}

export async function fetchSkills(filters: SkillCatalogFilters = {}): Promise<SkillDefinition[]> {
  const params = new URLSearchParams()
  if (filters.blockType) params.set('blockType', filters.blockType)
  if (filters.adapter) params.set('adapter', filters.adapter)
  if (filters.category) params.set('category', filters.category)
  const query = params.size ? `?${params.toString()}` : ''
  const response = await fetchJson<{ skills: SkillDefinition[] }>(`/api/skills${query}`)
  return response.skills
}

export async function fetchSkill(skillId: string): Promise<SkillDefinition> {
  return fetchJson<SkillDefinition>(`/api/skills/${encodeURIComponent(skillId)}`)
}

export async function fetchBlockSkills(workflowId: string, blockId: string): Promise<SkillDefinition[]> {
  const response = await fetchJson<{ skills: SkillDefinition[] }>(`/api/workflows/${workflowId}/blocks/${blockId}/skills`)
  return response.skills
}

export async function queryOnlineRetrieval(request: RetrievalQueryRequest): Promise<RetrievalQueryResponse> {
  return fetchJson<RetrievalQueryResponse>('/api/retrieval/query', {
    method: 'POST',
    body: JSON.stringify(request),
  })
}

export async function fetchRetrievalMemory(filters: { workflowId?: string; runId?: string; blockId?: string } = {}): Promise<RetrievalMemoryItem[]> {
  const params = new URLSearchParams()
  if (filters.workflowId) params.set('workflowId', filters.workflowId)
  if (filters.runId) params.set('runId', filters.runId)
  if (filters.blockId) params.set('blockId', filters.blockId)
  const query = params.size ? `?${params.toString()}` : ''
  const response = await fetchJson<{ memory: RetrievalMemoryItem[] }>(`/api/retrieval/memory${query}`)
  return response.memory
}

export async function createWorkflowRunWithBackend(request: WorkflowRunRequest): Promise<BackendRunSummary> {
  const response = await fetchJson<BackendRunSummary>('/api/workflows/runs', {
    method: 'POST',
    body: JSON.stringify({
      workflowId: request.planner.id,
      prompt: request.prompt,
      planner: request.planner,
      graph: request.graph,
      branchId: request.branchId,
      adapterMode: 'local',
      background: true,
    }),
  })
  return {
    ...response,
    id: response.id ?? response.runId ?? `run-${request.planner.id}`,
    scenarioId: response.scenarioId ?? request.planner.id,
    status: response.status ?? 'running',
    createdAt: response.createdAt ?? new Date().toISOString(),
  }
}

export async function fetchWorkflowRunSummary(runId: string): Promise<BackendRunSummary> {
  const response = await fetchJson<BackendRunSummary>(`/api/workflows/runs/${encodeURIComponent(runId)}`)
  return {
    ...response,
    id: response.id ?? response.runId ?? runId,
    scenarioId: response.scenarioId ?? '',
    status: response.status ?? 'running',
    createdAt: response.createdAt ?? new Date().toISOString(),
  }
}

export function subscribeToWorkflowRunEvents(
  runId: string,
  onEvent: (event: ExecutionEvent) => void,
  onComplete: () => void | Promise<void>,
): { unsubscribe: () => void } {
  const socket = new WebSocket(`${wsBase()}/ws/workflows/runs/${runId}/events`)
  let closedByClient = false

  socket.onmessage = (message) => {
    onEvent(JSON.parse(message.data) as ExecutionEvent)
  }
  socket.onclose = () => {
    if (!closedByClient) void onComplete()
  }

  return {
    unsubscribe: () => {
      closedByClient = true
      socket.close()
    },
  }
}

export async function retryWorkflowRunWithBackend(runId: string, blockId: string): Promise<RetryResponse> {
  return fetchJson<RetryResponse>(`/api/workflows/runs/${runId}/retry`, {
    method: 'POST',
    body: JSON.stringify({ blockId }),
  })
}

export async function compileDirectiveWithBackend(workflowId: string, request: CompileDirectiveRequest): Promise<DirectiveCompileResponse> {
  return fetchJson<DirectiveCompileResponse>(`/api/workflows/${workflowId}/directives/compile`, {
    method: 'POST',
    body: JSON.stringify(request),
  })
}
