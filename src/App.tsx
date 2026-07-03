import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import clsx from 'clsx'
import {
  Activity,
  AlertTriangle,
  Boxes,
  Bug,
  Cable,
  CheckCircle2,
  ChevronRight,
  CircleStop,
  Cpu,
  Download,
  FileText,
  FlaskConical,
  Gauge,
  GitBranch,
  HardDrive,
  History,
  MessageSquare,
  Network,
  Play,
  RotateCcw,
  Route,
  Save,
  Search,
  Server,
  Settings2,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Wand2,
  Workflow,
  type LucideIcon,
} from 'lucide-react'
import { apiContracts, appTestCases, conversationBranches, plannerCases, track03Notes } from './data/presets'
import { createInitialWorkflowRuntime } from './services/workflowPreviewApi'
import {
  compileDirectiveWithBackend,
  createWorkflowRunWithBackend,
  fetchBlockAgentPlan,
  fetchBlockSkills,
  fetchWorkflowRunSummary,
  planWorkflowWithBackend,
  retryWorkflowRunWithBackend,
  subscribeToWorkflowRunEvents,
} from './services/backendClient'
import {
  buildPlannerResult,
  getPlannerCaseById,
  hydrateWorkflowBlock,
} from './services/workflowPlannerPreview'
import type {
  AgentInstruction,
  AgentPromptTrace,
  AgentStep,
  AppTestCase,
  BlockAgentPlan,
  ConversationBranch,
  ConversationMessage,
  ExecutionEvent,
  PlannerCase,
  PlannerResult,
  RunSummary,
  SkillDefinition,
  StageRuntime,
  StepProgressState,
  UserDirective,
  WorkflowBlockCategory,
  WorkflowBlockData,
  WorkflowBlockSpec,
  WorkflowEdgeSpec,
  WorkflowGraph,
  WorkflowLoopPolicy,
} from './types'

type InspectorTab = 'context' | 'directive' | 'api' | 'debug' | 'tests'

const initialPlannerResult = buildPlannerResult(plannerCases[0].prompt, plannerCases[0].id)

const categoryIcons: Record<WorkflowBlockCategory, LucideIcon> = {
  intent: Route,
  environment: HardDrive,
  retrieval: Search,
  model: Boxes,
  download: Download,
  validation: ShieldCheck,
  conversion: Network,
  optimization: Sparkles,
  runtime: Cpu,
  deploy: Server,
  inference: MessageSquare,
  test: FlaskConical,
  evaluation: Gauge,
  control: Activity,
  artifact: FileText,
}

const edgeKindLabels = {
  normal: '常规',
  condition: '条件',
  error: '错误',
  retry: '重试',
  rollback: '回滚',
  parallel: '并行',
  'human-approval': '人工确认',
} as const

const loopTypeLabels: Record<WorkflowLoopPolicy['type'], string> = {
  retry: '重试',
  repair: '修复',
  optimization: '优化',
  validation: '校验',
  rollback: '回滚',
  'human-review': '人工复核',
}

const eventKindLabels: Record<ExecutionEvent['kind'], string> = {
  'stage-start': 'Block 开始',
  'stage-complete': 'Block 完成',
  info: '信息',
  metric: '指标',
  error: '错误',
  retry: '重试',
  api: '接口',
  'agent-prompt': 'Agent Prompt',
  'step-start': '子步骤开始',
  'step-progress': '子步骤进度',
  'step-complete': '子步骤完成',
}

const statusLabels: Record<StageRuntime['status'], string> = {
  idle: '等待',
  running: '运行中',
  complete: '完成',
  error: '错误',
  paused: '暂停',
}

function statusIcon(status: StageRuntime['status']) {
  if (status === 'complete') return CheckCircle2
  if (status === 'error') return AlertTriangle
  if (status === 'running') return Activity
  return History
}

function orderedBlocks(blocks: WorkflowBlockSpec[]) {
  return [...blocks].sort((left, right) => left.position.x - right.position.x || left.position.y - right.position.y)
}

function hydrateBlock(block: WorkflowBlockSpec, runtime: Record<string, StageRuntime>, selected: boolean): WorkflowBlockData {
  const item = runtime[block.id]
  const data = hydrateWorkflowBlock(block, selected, item?.status ?? 'idle', item?.attempt ?? 0)
  return {
    ...data,
    summary: item && item.lastMessage !== 'Waiting' ? item.lastMessage : data.summary,
  }
}

function graphFromState(blocks: WorkflowBlockSpec[], edges: WorkflowEdgeSpec[], planner: PlannerResult): WorkflowGraph {
  const fallbackFailureBlockId = blocks.some((block) => block.id === planner.graph.failureBlockId)
    ? planner.graph.failureBlockId
    : blocks[0]?.id ?? 'workflow'

  return {
    blocks,
    edges,
    loops: planner.graph.loops,
    failureBlockId: fallbackFailureBlockId,
    retryStrategy: planner.graph.retryStrategy,
    expectedOutcome: planner.graph.expectedOutcome,
  }
}

function formatEventKind(kind: ExecutionEvent['kind']) {
  return eventKindLabels[kind] ?? kind
}

function formatStatus(status: StageRuntime['status']) {
  return statusLabels[status] ?? status
}

function numberMetric(metrics: ExecutionEvent['metrics'] | undefined, key: string) {
  const value = metrics?.[key]
  return typeof value === 'number' ? value : undefined
}

function stringMetric(metrics: ExecutionEvent['metrics'] | undefined, key: string) {
  const value = metrics?.[key]
  return typeof value === 'string' ? value : undefined
}

function clampProgress(value: number | undefined, fallback = 0) {
  if (value === undefined || Number.isNaN(value)) return fallback
  return Math.max(0, Math.min(100, Math.round(value)))
}

function stepStateFromEvent(eventItem: ExecutionEvent, current?: StepProgressState): StepProgressState | null {
  const stepId = stringMetric(eventItem.metrics, 'stepId')
  if (!stepId) return null
  const title = stringMetric(eventItem.metrics, 'stepTitle') ?? current?.title ?? stepId
  const progressPct = clampProgress(numberMetric(eventItem.metrics, 'stepProgressPct'), current?.progressPct ?? 0)
  const status: StepProgressState['status'] =
    eventItem.kind === 'step-complete'
      ? eventItem.message.includes('失败') || eventItem.message.includes('中断')
        ? 'error'
        : 'complete'
      : 'running'
  return {
    id: stepId,
    title,
    status,
    progressPct: status === 'complete' ? 100 : progressPct,
    message: eventItem.message,
    detail: eventItem.detail,
    updatedAt: eventItem.timestamp,
    metrics: eventItem.metrics,
  }
}

function blockProgressFromRuntime(stage?: StageRuntime) {
  if (!stage) return 0
  if (stage.status === 'complete') return 100
  if (stage.status === 'error') return stage.progressPct ?? 0
  return clampProgress(stage.progressPct, stage.status === 'running' ? 5 : 0)
}

function formatTraceValue(value: unknown) {
  if (value === undefined || value === null || value === '') return ''
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function traceFromEvent(eventItem: ExecutionEvent): AgentPromptTrace | null {
  if (!eventItem.trace) return null
  return {
    ...eventItem.trace,
    runId: eventItem.runId,
    stageId: eventItem.stageId,
    stage: eventItem.stage,
    timestamp: eventItem.timestamp,
  }
}

function patchBranchMessages(branches: ConversationBranch[], branchId: string, messages: ConversationMessage[]) {
  return branches.map((branch) => {
    if (branch.id !== branchId) return branch
    return {
      ...branch,
      messages: [...branch.messages, ...messages],
    }
  })
}

function message(role: ConversationMessage['role'], content: string): ConversationMessage {
  return {
    id: `msg-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`,
    role,
    content,
    time: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
  }
}

function emptyPanel(title: string, detail: string) {
  return (
    <div className="stack-empty">
      <Activity size={18} />
      <strong>{title}</strong>
      <p>{detail}</p>
    </div>
  )
}

function chunkItems<T>(items: T[], size: number) {
  const rows: Array<Array<{ item: T; index: number }>> = []
  for (let index = 0; index < items.length; index += size) {
    rows.push(items.slice(index, index + size).map((item, offset) => ({ item, index: index + offset })))
  }
  return rows
}

function FlowRows<T>({
  items,
  columns,
  className,
  getKey,
  getItemId,
  renderItem,
  loopPolicies = [],
  selectedLoopId,
  onSelectLoop,
}: {
  items: T[]
  columns: number
  className: string
  getKey: (item: T, index: number) => string
  getItemId?: (item: T, index: number) => string
  renderItem: (item: T, index: number) => ReactNode
  loopPolicies?: WorkflowLoopPolicy[]
  selectedLoopId?: string | null
  onSelectLoop?: (loopId: string) => void
}) {
  const rows = chunkItems(items, Math.max(columns, 1))
  const getLoopForId = (id?: string) => (id ? loopPolicies.find((policy) => policy.includedBlockIds.includes(id)) : undefined)
  const rowHasLoop = (row: Array<{ item: T; index: number }>, policy: WorkflowLoopPolicy) =>
    row.some(({ item, index }) => policy.includedBlockIds.includes(getItemId?.(item, index) ?? ''))

  return (
    <div className={clsx('local-flow', className)}>
      {rows.map((row, rowIndex) => {
        const isReverse = rowIndex % 2 === 1
        const visibleRow = isReverse ? [...row].reverse() : row
        const visibleIds = visibleRow.map(({ item, index }) => getItemId?.(item, index) ?? '')
        const nextRow = rows[rowIndex + 1]
        const turnLoop = nextRow ? loopPolicies.find((policy) => rowHasLoop(row, policy) && rowHasLoop(nextRow, policy)) : undefined

        return (
          <div className="flow-row-wrap" key={`row-${rowIndex}`}>
            <div className={clsx('flow-row', isReverse && 'is-reverse')}>
              {visibleRow.map(({ item, index }, visualIndex) => {
                const itemId = visibleIds[visualIndex]
                const loopPolicy = getLoopForId(itemId)
                const previousId = visibleIds[visualIndex - 1]
                const nextId = visibleIds[visualIndex + 1]
                const isLoopStart = Boolean(loopPolicy && (!previousId || !loopPolicy.includedBlockIds.includes(previousId)))
                const isLoopEnd = Boolean(loopPolicy && (!nextId || !loopPolicy.includedBlockIds.includes(nextId)))
                const connectorLoop = loopPolicy && nextId && loopPolicy.includedBlockIds.includes(nextId)

                return (
                  <div
                    className={clsx(
                      'flow-unit',
                      loopPolicy && 'is-in-loop',
                      loopPolicy?.id === selectedLoopId && 'is-selected-loop',
                      isLoopStart && 'is-loop-start',
                      isLoopEnd && 'is-loop-end',
                    )}
                    data-loop-id={loopPolicy?.id}
                    key={getKey(item, index)}
                  >
                    {loopPolicy ? (
                      <>
                        <span className="loop-rail loop-rail-top" aria-hidden="true" />
                        <span className="loop-rail loop-rail-bottom" aria-hidden="true" />
                        {isLoopStart ? <span className="loop-rail loop-rail-start" aria-hidden="true" /> : null}
                        {isLoopEnd ? <span className="loop-rail loop-rail-end" aria-hidden="true" /> : null}
                      </>
                    ) : null}
                    {loopPolicy && isLoopStart ? (
                      <button
                        className="loop-tag"
                        type="button"
                        title={`${loopPolicy.label}: max ${loopPolicy.maxIterations}`}
                        onClick={(eventItem) => {
                          eventItem.stopPropagation()
                          onSelectLoop?.(loopPolicy.id)
                        }}
                      >
                        {loopTypeLabels[loopPolicy.type]} x{loopPolicy.maxIterations}
                      </button>
                    ) : null}
                    {renderItem(item, index)}
                    {visualIndex < visibleRow.length - 1 ? (
                      <div className={clsx('flow-connector', connectorLoop && 'is-loop-connector')} aria-hidden="true">
                        <ChevronRight size={16} />
                      </div>
                    ) : null}
                  </div>
                )
              })}
            </div>
            {rowIndex < rows.length - 1 ? (
              <div
                className={clsx(
                  'row-turn-connector',
                  isReverse && 'is-reverse',
                  turnLoop && 'is-loop-turn',
                  turnLoop?.id === selectedLoopId && 'is-selected-loop',
                )}
                aria-hidden="true"
              >
                <span />
                <ChevronRight size={16} />
                {turnLoop ? <small>{loopTypeLabels[turnLoop.type]}</small> : null}
              </div>
            ) : null}
          </div>
        )
      })}
    </div>
  )
}

export function App() {
  const [plannerPrompt, setPlannerPrompt] = useState(initialPlannerResult.prompt)
  const [activePlanner, setActivePlanner] = useState(initialPlannerResult)
  const [activePlannerCaseId, setActivePlannerCaseId] = useState(initialPlannerResult.id)
  const [workflowBlocks, setWorkflowBlocks] = useState<WorkflowBlockSpec[]>(initialPlannerResult.graph.blocks)
  const [workflowEdges, setWorkflowEdges] = useState<WorkflowEdgeSpec[]>(initialPlannerResult.graph.edges)
  const [activeBlockId, setActiveBlockId] = useState<string | null>(null)
  const [activeStepId, setActiveStepId] = useState<string | null>(null)
  const [activeInstructionId, setActiveInstructionId] = useState<string | null>(null)
  const [activeLoopId, setActiveLoopId] = useState<string | null>(null)
  const [activeBranchId, setActiveBranchId] = useState(conversationBranches[0].id)
  const [branches, setBranches] = useState(conversationBranches)
  const [composer, setComposer] = useState('')
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>('context')
  const [directiveText, setDirectiveText] = useState('')
  const [directives, setDirectives] = useState<UserDirective[]>([])
  const [runtime, setRuntime] = useState<Record<string, StageRuntime>>(() => createInitialWorkflowRuntime(initialPlannerResult.graph.blocks))
  const [events, setEvents] = useState<ExecutionEvent[]>([])
  const [debugTraces, setDebugTraces] = useState<AgentPromptTrace[]>(initialPlannerResult.agentTraces ?? [])
  const [currentRun, setCurrentRun] = useState<RunSummary | null>(null)
  const [isPlanning, setIsPlanning] = useState(false)
  const [isRunning, setIsRunning] = useState(false)
  const [blockPlanCache, setBlockPlanCache] = useState<Record<string, BlockAgentPlan>>({})
  const [blockSkillCache, setBlockSkillCache] = useState<Record<string, SkillDefinition[]>>({})
  const subscriptionRef = useRef<{ unsubscribe: () => void } | null>(null)
  const planStackRef = useRef<HTMLElement | null>(null)
  const [flowColumns, setFlowColumns] = useState(2)

  const activeBranch = useMemo(
    () => branches.find((branch) => branch.id === activeBranchId) ?? branches[0],
    [activeBranchId, branches],
  )
  const graph = useMemo(() => graphFromState(workflowBlocks, workflowEdges, activePlanner), [activePlanner, workflowBlocks, workflowEdges])
  const sortedBlocks = useMemo(() => orderedBlocks(workflowBlocks), [workflowBlocks])
  const blockById = useMemo(() => new Map(workflowBlocks.map((block) => [block.id, block])), [workflowBlocks])
  const selectedBlockSpec = activeBlockId ? blockById.get(activeBlockId) ?? null : null
  const selectedBlockData = selectedBlockSpec ? hydrateBlock(selectedBlockSpec, runtime, true) : null
  const selectedPlanCacheKey = selectedBlockSpec ? `${activePlanner.id}:${selectedBlockSpec.id}` : null
  const selectedPlan = useMemo<BlockAgentPlan | null>(() => {
    if (!selectedBlockSpec || !selectedBlockData) return null
    if (selectedPlanCacheKey && blockPlanCache[selectedPlanCacheKey]) return blockPlanCache[selectedPlanCacheKey]
    return null
  }, [blockPlanCache, selectedBlockData, selectedBlockSpec, selectedPlanCacheKey])
  const selectedBlockSkills = useMemo<SkillDefinition[]>(() => {
    if (!selectedBlockSpec || !selectedPlanCacheKey) return []
    return blockSkillCache[selectedPlanCacheKey] ?? []
  }, [blockSkillCache, selectedBlockSpec, selectedPlanCacheKey])
  const selectedSkillNameById = useMemo(
    () => new Map(selectedBlockSkills.map((skill) => [skill.id, skill.name])),
    [selectedBlockSkills],
  )
  const selectedPlanSkillIds = useMemo(
    () => selectedPlan?.skills ?? selectedBlockSkills.map((skill) => skill.id),
    [selectedBlockSkills, selectedPlan?.skills],
  )
  const selectedStep = useMemo<AgentStep | null>(() => {
    if (!selectedPlan || !activeStepId) return null
    return selectedPlan.steps.find((step) => step.id === activeStepId) ?? null
  }, [activeStepId, selectedPlan])
  const selectedBlockRuntime = selectedBlockSpec ? runtime[selectedBlockSpec.id] : undefined
  const selectedRuntimeSteps = selectedBlockRuntime?.steps ?? {}
  const selectedStepProgress = activeStepId ? selectedRuntimeSteps[activeStepId] : undefined
  const selectedEffectiveStepProgress =
    selectedStepProgress ??
    (selectedStep?.id.includes('execute-runbook') ? selectedRuntimeSteps[selectedBlockRuntime?.currentStepId ?? ''] : undefined)
  const selectedInstruction = useMemo<AgentInstruction | null>(() => {
    if (!selectedStep || !activeInstructionId) return null
    return selectedStep.instructions.find((instruction) => instruction.id === activeInstructionId) ?? null
  }, [activeInstructionId, selectedStep])
  const connectedEdges = useMemo(
    () => workflowEdges.filter((edge) => edge.source === activeBlockId || edge.target === activeBlockId),
    [activeBlockId, workflowEdges],
  )
  const selectedLoop = useMemo(
    () => (activeLoopId ? graph.loops.find((loopPolicy) => loopPolicy.id === activeLoopId) ?? null : null),
    [activeLoopId, graph.loops],
  )
  const selectedBlockLoops = useMemo(
    () => (activeBlockId ? graph.loops.filter((loopPolicy) => loopPolicy.includedBlockIds.includes(activeBlockId)) : []),
    [activeBlockId, graph.loops],
  )
  const blockEvents = useMemo(() => events.filter((event) => event.stageId === activeBlockId), [activeBlockId, events])
  const instructionEvents = useMemo(() => {
    if (!selectedBlockData) return []
    return events
      .filter((event) => event.stageId === selectedBlockData.blockId)
      .filter((event) => !activeStepId || stringMetric(event.metrics, 'stepId') === activeStepId || !stringMetric(event.metrics, 'stepId'))
      .slice(0, 4)
  }, [activeStepId, events, selectedBlockData])
  const latestError = useMemo(() => events.find((eventItem) => eventItem.kind === 'error'), [events])
  const visibleDebugTraces = useMemo(
    () => (activeBlockId ? debugTraces.filter((trace) => !trace.stageId || trace.stageId === activeBlockId) : debugTraces),
    [activeBlockId, debugTraces],
  )
  const completedCount = useMemo(() => Object.values(runtime).filter((stage) => stage.status === 'complete').length, [runtime])
  const errorCount = useMemo(() => Object.values(runtime).filter((stage) => stage.status === 'error').length, [runtime])
  const currentBlock = workflowBlocks.find((block) => runtime[block.id]?.status === 'running')
  const progress = workflowBlocks.length ? Math.round((completedCount / workflowBlocks.length) * 100) : 0

  useEffect(() => {
    return () => subscriptionRef.current?.unsubscribe()
  }, [])

  useEffect(() => {
    const node = planStackRef.current
    if (!node) return

    const updateColumns = (width: number) => {
      if (width >= 1180) {
        setFlowColumns(4)
      } else if (width >= 860) {
        setFlowColumns(3)
      } else if (width >= 620) {
        setFlowColumns(2)
      } else {
        setFlowColumns(1)
      }
    }

    updateColumns(node.getBoundingClientRect().width)
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0]
      if (entry) updateColumns(entry.contentRect.width)
    })
    observer.observe(node)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!selectedBlockSpec) return
    const cacheKey = `${activePlanner.id}:${selectedBlockSpec.id}`
    const needsPlan = !blockPlanCache[cacheKey]
    const needsSkills = !blockSkillCache[cacheKey]
    if (!needsPlan && !needsSkills) return

    let cancelled = false
    if (needsPlan) {
      fetchBlockAgentPlan(activePlanner.id, selectedBlockSpec.id)
        .then((plan) => {
          if (cancelled) return
          setBlockPlanCache((current) => ({ ...current, [cacheKey]: plan }))
        })
        .catch(() => undefined)
    }
    if (needsSkills) {
      fetchBlockSkills(activePlanner.id, selectedBlockSpec.id)
        .then((skills) => {
          if (cancelled) return
          setBlockSkillCache((current) => ({ ...current, [cacheKey]: skills }))
        })
        .catch(() => undefined)
    }

    return () => {
      cancelled = true
    }
  }, [activePlanner.id, blockPlanCache, blockSkillCache, selectedBlockSpec])

  const stopRun = useCallback(() => {
    subscriptionRef.current?.unsubscribe()
    subscriptionRef.current = null
    setIsRunning(false)
    setCurrentRun((run) => (run ? { ...run, status: 'stopped' } : run))
  }, [])

  const resetSelection = useCallback(() => {
    setActiveBlockId(null)
    setActiveStepId(null)
    setActiveInstructionId(null)
    setActiveLoopId(null)
  }, [])

  const resetRun = useCallback(() => {
    subscriptionRef.current?.unsubscribe()
    subscriptionRef.current = null
    const nextGraph = graphFromState(workflowBlocks, workflowEdges, activePlanner)
    setRuntime(createInitialWorkflowRuntime(nextGraph.blocks))
    setEvents([])
    setDebugTraces([])
    setCurrentRun(null)
    setIsRunning(false)
  }, [activePlanner, workflowBlocks, workflowEdges])

  const applyEvent = useCallback((eventItem: ExecutionEvent) => {
    setEvents((currentEvents) => [eventItem, ...currentEvents].slice(0, 300))
    const trace = traceFromEvent(eventItem)
    if (trace) {
      setDebugTraces((currentTraces) => [trace, ...currentTraces].slice(0, 500))
    }
    setRuntime((currentRuntime) => {
      const currentBlockRuntime = currentRuntime[eventItem.stageId] ?? { status: 'idle', attempt: 0, lastMessage: 'Waiting' }
      let status: StageRuntime['status'] = currentBlockRuntime.status

      if (eventItem.kind === 'stage-start') status = 'running'
      if (eventItem.kind === 'stage-complete') status = 'complete'
      if (eventItem.kind === 'error') status = 'error'
      if (eventItem.kind === 'retry') status = 'running'
      if (eventItem.kind === 'step-start' || eventItem.kind === 'step-progress') status = 'running'
      if (eventItem.kind === 'step-complete' && status === 'idle') status = 'running'
      if ((eventItem.kind === 'api' || eventItem.kind === 'metric' || eventItem.kind === 'info') && status === 'idle') status = 'running'

      const stepState = stepStateFromEvent(eventItem, currentBlockRuntime.steps?.[stringMetric(eventItem.metrics, 'stepId') ?? ''])
      const progressPct = eventItem.kind === 'stage-complete'
        ? 100
        : clampProgress(numberMetric(eventItem.metrics, 'progressPct'), currentBlockRuntime.progressPct ?? (status === 'running' ? 5 : 0))

      return {
        ...currentRuntime,
        [eventItem.stageId]: {
          status,
          attempt: Math.max(currentBlockRuntime.attempt, eventItem.attempt),
          lastMessage: eventItem.message,
          progressPct,
          currentStepId: stepState?.id ?? currentBlockRuntime.currentStepId,
          currentStepTitle: stepState?.title ?? currentBlockRuntime.currentStepTitle,
          steps: stepState
            ? {
                ...(currentBlockRuntime.steps ?? {}),
                [stepState.id]: stepState,
              }
            : currentBlockRuntime.steps,
        },
      }
    })
  }, [])

  const generateWorkflow = useCallback(
    async (prompt: string, forcedCaseId?: string) => {
      stopRun()
      setIsPlanning(true)
      setBranches((currentBranches) =>
        patchBranchMessages(currentBranches, activeBranchId, [
          message('user', prompt),
          message('system', 'Planner request sent to backend. Waiting for agent response...'),
        ]),
      )
      let planner: PlannerResult
      try {
        planner = await planWorkflowWithBackend(prompt, activeBranchId, forcedCaseId)
      } catch (error) {
        setBranches((currentBranches) =>
          patchBranchMessages(currentBranches, activeBranchId, [
            message('system', `Backend planner failed: ${error instanceof Error ? error.message : 'unknown error'}`),
          ]),
        )
        setIsPlanning(false)
        return
      }
      setIsPlanning(false)
      setActivePlanner(planner)
      setActivePlannerCaseId(planner.id)
      setPlannerPrompt(planner.prompt)
      setWorkflowBlocks(planner.graph.blocks)
      setWorkflowEdges(planner.graph.edges)
      setRuntime(createInitialWorkflowRuntime(planner.graph.blocks))
      setEvents([])
      setDebugTraces(planner.agentTraces ?? [])
      setCurrentRun(null)
      setBlockPlanCache({})
      setBlockSkillCache({})
      setInspectorTab('context')
      resetSelection()
      setBranches((currentBranches) =>
        patchBranchMessages(currentBranches, activeBranchId, [
          message('assistant', `Planner generated a runbook with ${planner.graph.blocks.length} blocks and ${planner.branches.join(', ')}.`),
        ]),
      )
    },
    [activeBranchId, resetSelection, stopRun],
  )

  const startRun = useCallback(async () => {
    subscriptionRef.current?.unsubscribe()
    const nextGraph = graphFromState(workflowBlocks, workflowEdges, activePlanner)
    const planner = { ...activePlanner, graph: nextGraph }

    setActivePlanner(planner)
    setRuntime(createInitialWorkflowRuntime(nextGraph.blocks))
    setEvents([])
    setIsRunning(true)

    try {
      const run = await createWorkflowRunWithBackend({ prompt: plannerPrompt, planner, graph: nextGraph, branchId: activeBranchId })
      setCurrentRun({ ...run, status: 'running' })
      subscriptionRef.current = subscribeToWorkflowRunEvents(run.id, applyEvent, async () => {
        try {
          const summary = await fetchWorkflowRunSummary(run.id)
          setCurrentRun((current) => (current ? { ...current, ...summary } : summary))
        } catch {
          setCurrentRun((current) => (current ? { ...current, status: 'stopped' } : current))
        } finally {
          setIsRunning(false)
        }
      })
    } catch (error) {
      const runId = `backend-error-${Date.now().toString(36)}`
      setCurrentRun({ id: runId, scenarioId: planner.id, createdAt: new Date().toISOString(), status: 'error' })
      applyEvent({
        id: `${runId}-run-error`,
        runId,
        stageId: nextGraph.blocks[0]?.id ?? 'workflow',
        stage: 'Backend',
        kind: 'error',
        attempt: 1,
        message: 'Backend run failed',
        detail: error instanceof Error ? error.message : 'Unknown backend error.',
        timestamp: new Date().toISOString(),
      })
      setIsRunning(false)
    }
  }, [activeBranchId, activePlanner, applyEvent, plannerPrompt, workflowBlocks, workflowEdges])

  const retryFailedBlock = useCallback(async () => {
    if (!latestError) return
    if (currentRun?.id) {
      try {
        setIsRunning(true)
        const response = await retryWorkflowRunWithBackend(currentRun.id, latestError.stageId)
        response.events.forEach(applyEvent)
        setIsRunning(false)
        return
      } catch (error) {
        setIsRunning(false)
        applyEvent({
          id: `retry-error-${Date.now().toString(36)}`,
          runId: currentRun.id,
          stageId: latestError.stageId,
          stage: latestError.stage,
          kind: 'error',
          attempt: latestError.attempt,
          message: 'Backend retry failed',
          detail: error instanceof Error ? error.message : 'Unknown backend error.',
          timestamp: new Date().toISOString(),
        })
      }
    }
  }, [applyEvent, currentRun?.id, latestError])

  const selectBlock = useCallback((blockId: string) => {
    setActiveBlockId(blockId)
    setActiveStepId(null)
    setActiveInstructionId(null)
    setInspectorTab('context')
  }, [])

  const selectLoop = useCallback((loopId: string) => {
    setActiveLoopId(loopId)
    setInspectorTab('context')
  }, [])

  const selectStep = useCallback((stepId: string) => {
    setActiveStepId(stepId)
    setActiveInstructionId(null)
    setInspectorTab('context')
  }, [])

  const selectInstruction = useCallback((instructionId: string) => {
    setActiveInstructionId(instructionId)
    setInspectorTab('context')
  }, [])

  const forkBranch = useCallback(() => {
    const newBranch: ConversationBranch = {
      id: `branch-${Date.now().toString(36)}`,
      parentId: activeBranchId,
      title: `${activeBranch.title} fork`,
      status: 'candidate',
      summary: `Forked from ${activeBranch.title} for ${activePlanner.title}.`,
      messages: [message('system', `Branch created from ${activeBranch.title}.`)],
    }
    setBranches((currentBranches) => [...currentBranches, newBranch])
    setActiveBranchId(newBranch.id)
  }, [activeBranch.title, activeBranchId, activePlanner.title])

  const addMessage = useCallback(() => {
    const content = composer.trim()
    if (!content) return
    setBranches((currentBranches) => patchBranchMessages(currentBranches, activeBranchId, [message('user', content)]))
    setComposer('')
  }, [activeBranchId, composer])

  const loadPlannerCase = useCallback(
    (plannerCase: PlannerCase) => {
      generateWorkflow(plannerCase.prompt, plannerCase.id)
      setInspectorTab('tests')
    },
    [generateWorkflow],
  )

  const loadTestCase = useCallback(
    (testCase: AppTestCase) => {
      const plannerCase = getPlannerCaseById(testCase.scenarioId)
      loadPlannerCase(plannerCase)
    },
    [loadPlannerCase],
  )

  const applyDirective = useCallback(async () => {
    const text = directiveText.trim()
    if (!text) return
    const targetId = selectedInstruction?.id ?? selectedStep?.id ?? selectedLoop?.id ?? selectedBlockData?.blockId ?? activePlanner.id
    const scope: UserDirective['scope'] = selectedInstruction
      ? 'instruction'
      : selectedStep
        ? 'step'
        : selectedLoop
          ? 'loop'
          : selectedBlockData
            ? 'block'
            : 'workflow'
    let directive: UserDirective

    try {
      const compiled = await compileDirectiveWithBackend(activePlanner.id, { text, scope: scope === 'loop' ? 'loop' : scope, targetId, dryRun: true })
      directive = {
        id: compiled.directiveId,
        scope,
        targetId,
        text,
        parsedEffect: compiled.reasoningTrace.join(' '),
        status: compiled.requiresApproval ? 'requires-approval' : 'applied',
        diffPreview: compiled.diffPreview,
        createdAt: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
      }
      setDebugTraces((currentTraces) => [...(compiled.agentTraces ?? []), ...currentTraces].slice(0, 500))
    } catch {
      directive = {
        id: `directive-${Date.now().toString(36)}`,
        scope,
        targetId,
        text,
        parsedEffect: `Scoped directive for ${scope}: ${text}`,
        status: 'applied',
        diffPreview: [
          `scope: ${scope}`,
          `target: ${targetId}`,
          'affected plan: regenerate local steps before next run',
        ],
        createdAt: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
      }
    }

    setDirectives((current) => [directive, ...current].slice(0, 12))
    setBranches((currentBranches) =>
      patchBranchMessages(currentBranches, activeBranchId, [
        message('user', text),
        message('assistant', `Applied directive to ${scope} ${targetId}.`),
      ]),
    )
    setDirectiveText('')
  }, [activeBranchId, activePlanner.id, directiveText, selectedBlockData, selectedInstruction, selectedLoop, selectedStep])

  const selectedStatus = selectedBlockSpec ? runtime[selectedBlockSpec.id]?.status ?? 'idle' : 'idle'
  const SelectedStatusIcon = statusIcon(selectedStatus)

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand-block">
          <span className="brand-mark">
            <Workflow size={20} />
          </span>
          <div>
            <span>运行工作台</span>
            <h1>模型基础设施 Agent</h1>
          </div>
        </div>

        <section className="side-section">
          <div className="section-title">
            <Wand2 size={15} />
            <span>计划案例</span>
          </div>
          <div className="scenario-list">
            {plannerCases.map((plannerCase) => (
              <button
                key={plannerCase.id}
                type="button"
                className={clsx('scenario-item', plannerCase.id === activePlannerCaseId && 'is-active')}
                style={{ borderLeftColor: plannerCase.accent }}
                onClick={() => loadPlannerCase(plannerCase)}
              >
                <strong>{plannerCase.title}</strong>
                <span>{plannerCase.subtitle}</span>
              </button>
            ))}
          </div>
        </section>

        <section className="side-section">
          <div className="section-title">
            <GitBranch size={15} />
            <span>分支</span>
            <button type="button" title="创建分支" onClick={forkBranch}>
              <GitBranch size={14} />
            </button>
          </div>
          <div className="branch-list">
            {branches.map((branch) => (
              <button
                key={branch.id}
                type="button"
                className={clsx('branch-item', branch.id === activeBranchId && 'is-active')}
                onClick={() => setActiveBranchId(branch.id)}
              >
                <span className={clsx('branch-dot', branch.status)} />
                <div>
                  <strong>{branch.title}</strong>
                  <small>{branch.parentId ? `来自 ${branch.parentId}` : '根分支'}</small>
                </div>
              </button>
            ))}
          </div>
        </section>

        <section className="side-section thread-section">
          <div className="section-title">
            <MessageSquare size={15} />
            <span>{activeBranch.title}</span>
          </div>
          <div className="message-list">
            {activeBranch.messages.map((item) => (
              <div key={item.id} className={clsx('message', item.role)}>
                <span>{item.role}</span>
                <p>{item.content}</p>
                <small>{item.time}</small>
              </div>
            ))}
          </div>
          <div className="composer">
            <input value={composer} onChange={(eventItem) => setComposer(eventItem.target.value)} placeholder="分支备注" />
            <button type="button" title="保存备注" onClick={addMessage}>
              <Save size={15} />
            </button>
          </div>
        </section>
      </aside>

      <main className="main-pane">
        <header className="topbar planner-topbar">
          <div>
            <span className="eyebrow">Agent 运行工作台</span>
            <h2>{activePlanner.title}</h2>
            <p>{activePlanner.graph.expectedOutcome}</p>
          </div>
          <div className="run-actions">
            <button className="primary-action" type="button" title="生成计划" onClick={() => generateWorkflow(plannerPrompt)} disabled={isPlanning}>
              <Wand2 size={16} />
              <span>{isPlanning ? '规划中' : '规划'}</span>
            </button>
            <button className="primary-action" type="button" title="让后端执行工作流" onClick={startRun} disabled={isRunning || isPlanning}>
              <Play size={16} />
              <span>运行</span>
            </button>
            <button type="button" title="停止运行" onClick={stopRun} disabled={!isRunning}>
              <CircleStop size={16} />
            </button>
            <button type="button" title="重试失败 Block" onClick={retryFailedBlock} disabled={!latestError || isRunning}>
              <RotateCcw size={16} />
            </button>
            <button type="button" title="重置运行" onClick={resetRun}>
              <History size={16} />
            </button>
          </div>
        </header>

        <section className="planner-console">
          <div className="planner-input">
            <label htmlFor="planner-prompt">Goal prompt</label>
            <textarea id="planner-prompt" value={plannerPrompt} onChange={(eventItem) => setPlannerPrompt(eventItem.target.value)} />
          </div>
          <div className="planner-reasoning">
            {activePlanner.summary.map((item) => (
              <p key={item}>{item}</p>
            ))}
          </div>
          <div className="planner-chips">
            {activePlanner.constraints.map((item) => (
              <span key={item}>{item}</span>
            ))}
          </div>
        </section>

        <section className="track-notes">
          {track03Notes.map((note, index) => (
            <div key={note} className="note-pill">
              <span>{String(index + 1).padStart(2, '0')}</span>
              <p>{note}</p>
            </div>
          ))}
        </section>

        <section className="plan-stack-shell" ref={planStackRef}>
          <div className="flow-header">
            <div>
              <span className="eyebrow">计划栈</span>
              <h3>工作流、Block 计划、步骤细节、动作轨迹</h3>
            </div>
            <div className="run-meta">
              <span>{currentRun?.id ?? `${workflowBlocks.length} blocks / ${workflowEdges.length} edges / ${graph.loops.length} loops`}</span>
              <strong>{progress}%</strong>
            </div>
          </div>

          <div className="plan-stack">
            <section className="stack-panel">
              <div className="stack-panel-header">
                <div>
                  <span>层级 0</span>
                  <h4>工作流 Runbook</h4>
                </div>
                <small>{workflowBlocks.length} 个 Block / {graph.loops.length} 个循环</small>
              </div>
              {graph.loops.length ? (
                <div className="loop-policy-strip">
                  {graph.loops.map((loopPolicy) => (
                    <button
                      key={loopPolicy.id}
                      type="button"
                      className={clsx('loop-policy-chip', loopPolicy.id === activeLoopId && 'is-active')}
                      onClick={() => selectLoop(loopPolicy.id)}
                    >
                      <span>{loopTypeLabels[loopPolicy.type]}</span>
                      <strong>{loopPolicy.label}</strong>
                      <small>最多 {loopPolicy.maxIterations}</small>
                    </button>
                  ))}
                </div>
              ) : null}
              <FlowRows
                items={sortedBlocks}
                columns={flowColumns}
                className="workflow-flow"
                getKey={(block) => block.id}
                getItemId={(block) => block.id}
                loopPolicies={graph.loops}
                selectedLoopId={activeLoopId}
                onSelectLoop={selectLoop}
                renderItem={(block, index) => {
                  const data = hydrateBlock(block, runtime, block.id === activeBlockId)
                  const Icon = categoryIcons[data.category]
                  const StatusIcon = statusIcon(data.status)
                  const outgoingEdges = workflowEdges.filter((edge) => edge.source === block.id).slice(0, 3)
                  return (
                    <button
                      type="button"
                      className={clsx('flow-card workflow-flow-card', block.id === activeBlockId && 'is-active', `is-${data.status}`)}
                      onClick={() => selectBlock(block.id)}
                    >
                      <div className="flow-card-top">
                        <span className="flow-index">{String(index + 1).padStart(2, '0')}</span>
                        <span className="flow-icon">
                          <Icon size={15} />
                        </span>
                        <StatusIcon size={15} />
                      </div>
	                      <strong>{data.label}</strong>
	                      <small>{data.summary}</small>
	                      <div className="progress-block">
	                        <div className="progress-meta">
	                          <span>{formatStatus(data.status)}</span>
	                          <strong>{blockProgressFromRuntime(runtime[block.id])}%</strong>
	                        </div>
	                        <span className="progress-track">
	                          <span style={{ width: `${blockProgressFromRuntime(runtime[block.id])}%` }} />
	                        </span>
	                        {runtime[block.id]?.currentStepTitle ? <small>当前：{runtime[block.id]?.currentStepTitle}</small> : null}
	                      </div>
	                      {outgoingEdges.length ? (
                        <div className="flow-branches">
                          {outgoingEdges.map((edge) => (
                            <span key={edge.id} className={clsx('edge-chip', edge.kind)}>
                              {edgeKindLabels[edge.kind]} {'->'} {blockById.get(edge.target)?.label ?? edge.target}
                            </span>
                          ))}
                        </div>
                      ) : null}
                    </button>
                  )
                }}
              />
            </section>

            <section className="stack-panel">
              <div className="stack-panel-header">
                <div>
                  <span>层级 1</span>
                  <h4>Block Agent 计划</h4>
                </div>
                {selectedPlan ? <small>{selectedPlan.steps.length} 个步骤 / {selectedPlanSkillIds.length} 个技能</small> : <small>空</small>}
              </div>
              {selectedPlan && selectedBlockData ? (
                <div className="block-plan-layout">
                  <div className="plan-summary">
                    <div className="plan-title-row">
                      <SelectedStatusIcon size={16} />
                      <strong>{selectedBlockData.label}</strong>
                    </div>
                    <p>{selectedPlan.goal}</p>
                    <small>{selectedPlan.strategy}</small>
                    {selectedPlanSkillIds.length ? (
                      <div className="skill-chip-row">
                        {selectedPlanSkillIds.slice(0, 5).map((skillId) => (
                          <span key={skillId} className="skill-pill">
                            {selectedSkillNameById.get(skillId) ?? skillId}
                          </span>
                        ))}
                      </div>
                    ) : null}
                  </div>
                  <FlowRows
                    items={selectedPlan.steps}
                    columns={Math.min(flowColumns, 3)}
                    className="step-flow"
                    getKey={(item) => item.id}
	                    renderItem={(item, index) => {
	                      const runtimeStep = selectedRuntimeSteps[item.id] ?? (item.id.includes('execute-runbook') ? selectedRuntimeSteps[selectedBlockRuntime?.currentStepId ?? ''] : undefined)
	                      const stepPct = runtimeStep?.progressPct ?? (runtimeStep?.status === 'complete' ? 100 : 0)
	                      return (
	                        <button
	                          type="button"
	                          className={clsx('flow-card step-flow-card', item.id === activeStepId && 'is-active', runtimeStep && `is-${runtimeStep.status}`)}
	                          onClick={() => selectStep(item.id)}
	                        >
	                          <div className="flow-card-top">
	                            <span className="flow-index">{String(index + 1).padStart(2, '0')}</span>
	                            <span className="adapter-pill">{item.adapter}</span>
	                          </div>
	                          <strong>{item.title}</strong>
	                          <small>{runtimeStep?.message ?? item.purpose}</small>
	                          {runtimeStep ? (
	                            <div className="progress-block compact">
	                              <div className="progress-meta">
	                                <span>{runtimeStep.title}</span>
	                                <strong>{stepPct}%</strong>
	                              </div>
	                              <span className="progress-track">
	                                <span style={{ width: `${stepPct}%` }} />
	                              </span>
	                            </div>
	                          ) : null}
	                          {item.skillIds?.[0] ? (
	                            <span className="skill-pill">{selectedSkillNameById.get(item.skillIds[0]) ?? item.skillIds[0]}</span>
	                          ) : null}
	                        </button>
	                      )
	                    }}
	                  />
                </div>
              ) : (
	                emptyPanel('选择一个工作流 Block', '选中 Block 后会显示对应的 Agent 计划。')
              )}
            </section>

            <section className="stack-panel">
              <div className="stack-panel-header">
                <div>
	                  <span>层级 2</span>
	                  <h4>步骤细节</h4>
                </div>
	                {selectedStep ? <small>{selectedStep.instructions.length} 条指令</small> : <small>空</small>}
              </div>
              {selectedStep ? (
                <div className="step-detail-layout">
                  <div className="detail-copy">
                    <strong>{selectedStep.title}</strong>
                    <p>{selectedStep.instruction}</p>
	                    <div className="detail-grid">
	                      <div>
	                        <span>适配器</span>
	                        <strong>{selectedStep.adapter}</strong>
	                      </div>
	                      <div>
	                        <span>输出</span>
	                        <strong>{selectedStep.expectedOutput}</strong>
	                      </div>
	                      <div>
	                        <span>技能</span>
	                        <strong>
	                          {selectedStep.skillIds?.[0] ? selectedSkillNameById.get(selectedStep.skillIds[0]) ?? selectedStep.skillIds[0] : '未分配'}
	                        </strong>
	                      </div>
	                    </div>
	                    {selectedEffectiveStepProgress ? (
	                      <div className="step-live-status">
	                        <div className="progress-meta">
	                          <span>{selectedEffectiveStepProgress.title}</span>
	                          <strong>{selectedEffectiveStepProgress.progressPct}%</strong>
	                        </div>
	                        <span className="progress-track">
	                          <span style={{ width: `${selectedEffectiveStepProgress.progressPct}%` }} />
	                        </span>
	                        <p>{selectedEffectiveStepProgress.message}</p>
	                        {selectedEffectiveStepProgress.detail ? <small>{selectedEffectiveStepProgress.detail}</small> : null}
	                      </div>
	                    ) : null}
	                  </div>
                  <FlowRows
                    items={selectedStep.instructions}
                    columns={Math.min(flowColumns, 3)}
                    className="instruction-flow"
                    getKey={(item) => item.id}
                    renderItem={(item, index) => (
                      <button
                        type="button"
                        className={clsx('flow-card instruction-flow-card', item.id === activeInstructionId && 'is-active')}
                        onClick={() => selectInstruction(item.id)}
                      >
                        <div className="flow-card-top">
                          <span className="flow-index">{String(index + 1).padStart(2, '0')}</span>
                          <span className="adapter-pill">{item.adapter}</span>
                        </div>
                        <strong>{item.title}</strong>
                        <small>{item.expectedOutput}</small>
                        {item.skillName || item.skillId ? <span className="skill-pill">{item.skillName ?? item.skillId}</span> : null}
                      </button>
                    )}
                  />
                </div>
              ) : (
	                emptyPanel('选择一个计划步骤', '这里会显示指令、参数、检查项和失败模式。')
              )}
            </section>

            <section className="stack-panel">
                <div className="stack-panel-header">
                  <div>
	                    <span>层级 3</span>
	                    <h4>指令 / 动作轨迹</h4>
                  </div>
	                {selectedInstruction ? <small>{selectedInstruction.skillName ?? selectedInstruction.adapter}</small> : <small>空</small>}
              </div>
              {selectedInstruction ? (
                <div className="trace-layout">
                  <FlowRows
                    items={[
                      {
                        id: 'instruction',
                        node: (
                          <article className="flow-card trace-flow-card instruction-card">
                            <span className="adapter-pill">{selectedInstruction.adapter}</span>
                            {selectedInstruction.skillName || selectedInstruction.skillId ? (
                              <span className="skill-pill">{selectedInstruction.skillName ?? selectedInstruction.skillId}</span>
                            ) : null}
                            <strong>{selectedInstruction.title}</strong>
                            <small>{selectedInstruction.instruction}</small>
                            {selectedInstruction.commandTemplate ? <code>{selectedInstruction.commandTemplate}</code> : null}
                          </article>
                        ),
                      },
                      {
                        id: 'params',
                        node: (
                          <article className="flow-card trace-flow-card">
	                            <strong>使用参数</strong>
                            {selectedInstruction.paramsUsed.map((item) => (
                              <small key={item}>{item}</small>
                            ))}
                          </article>
                        ),
                      },
                      {
                        id: 'checks',
                        node: (
                          <article className="flow-card trace-flow-card">
	                            <strong>检查项</strong>
                            {selectedInstruction.checks.map((item) => (
                              <small key={item}>{item}</small>
                            ))}
                          </article>
                        ),
                      },
                      {
                        id: 'failure-modes',
                        node: (
                          <article className="flow-card trace-flow-card">
	                            <strong>失败模式</strong>
                            {selectedInstruction.failureModes.map((item) => (
                              <small key={item}>{item}</small>
                            ))}
                          </article>
                        ),
                      },
                      {
                        id: 'action-trace',
                        node: (
                          <article className="flow-card trace-flow-card">
	                            <strong>动作轨迹</strong>
	                            {instructionEvents.length === 0 ? <small>还没有动作轨迹。运行工作流后会收集事件。</small> : null}
                            {instructionEvents.map((event) => (
                              <span key={event.id} className={clsx('trace-chip', event.kind)}>
                                {formatEventKind(event.kind)}: {event.message}
                              </span>
                            ))}
                          </article>
                        ),
                      },
                    ]}
                    columns={Math.min(flowColumns, 3)}
                    className="trace-flow"
                    getKey={(item) => item.id}
                    renderItem={(item) => item.node}
                  />
                </div>
              ) : (
	                emptyPanel('选择一条指令', '这里会显示命令模板、适配器调用、日志、指标和产物。')
              )}
            </section>
          </div>
        </section>

        <section className="feedback-shell compact-feedback">
          <div className="feedback-summary">
            <div>
	              <span className="eyebrow">实时执行</span>
	              <h3>{currentBlock ? currentBlock.label ?? currentBlock.id : currentRun?.status === 'complete' ? '工作流完成' : '等待工作流'}</h3>
              <p>{latestError ? latestError.detail : activePlanner.risks[0]}</p>
            </div>
            <div className="metric-strip">
              <div>
	                <span>完成</span>
                <strong>{completedCount}</strong>
              </div>
              <div>
	                <span>错误</span>
                <strong>{errorCount}</strong>
              </div>
              <div>
	                <span>事件</span>
                <strong>{events.length}</strong>
              </div>
            </div>
          </div>

          <div className="event-log">
            {events.length === 0 ? (
              <div className="empty-log">
                <Activity size={18} />
	                <span>事件流空闲</span>
              </div>
            ) : (
              events.map((eventItem) => (
                <article key={eventItem.id} className={clsx('event-item', eventItem.kind)}>
                  <div className="event-time">
                    <span>{eventItem.timestamp}</span>
                    <small>{formatEventKind(eventItem.kind)}</small>
                  </div>
                  <div>
                    <strong>
	                      {eventItem.stage} / 第 {eventItem.attempt} 次
                    </strong>
	                    <p>{eventItem.message}</p>
	                    <small>{eventItem.detail}</small>
	                    {eventItem.diff ? <code>{eventItem.diff}</code> : null}
	                    {eventItem.trace ? (
	                      <details className="event-trace-details">
		                        <summary>{eventItem.trace.agent} prompt</summary>
	                        <pre>{eventItem.trace.messages.map((promptMessage) => `${promptMessage.role}: ${promptMessage.content}`).join('\n\n')}</pre>
	                      </details>
	                    ) : null}
	                  </div>
	                </article>
              ))
            )}
          </div>
        </section>
      </main>

      <aside className="inspector">
        <div className="tabbar">
          <button className={clsx(inspectorTab === 'context' && 'is-active')} type="button" onClick={() => setInspectorTab('context')}>
            <SlidersHorizontal size={15} />
	            <span>上下文</span>
          </button>
          <button className={clsx(inspectorTab === 'directive' && 'is-active')} type="button" onClick={() => setInspectorTab('directive')}>
            <MessageSquare size={15} />
	            <span>指令</span>
          </button>
          <button className={clsx(inspectorTab === 'api' && 'is-active')} type="button" onClick={() => setInspectorTab('api')}>
            <Cable size={15} />
            <span>API</span>
          </button>
          <button className={clsx(inspectorTab === 'debug' && 'is-active')} type="button" onClick={() => setInspectorTab('debug')}>
            <Bug size={15} />
	            <span>调试</span>
          </button>
          <button className={clsx(inspectorTab === 'tests' && 'is-active')} type="button" onClick={() => setInspectorTab('tests')}>
            <FlaskConical size={15} />
	            <span>测试</span>
          </button>
        </div>

        {inspectorTab === 'context' ? (
          <div className="inspector-scroll">
            <section className="selected-stage">
              <div className="section-title">
                <Settings2 size={15} />
	                <span>{selectedBlockData?.label ?? '未选择 Block'}</span>
              </div>
	              <p>{selectedBlockData?.description ?? '在层级 0 选择一个工作流 Block，查看它的契约和本地 Agent 计划。'}</p>
              {selectedBlockData ? (
                <>
                  <div className="preset-row">
                    <span>{selectedBlockData.category}</span>
                    <span>{selectedBlockData.adapter}</span>
                    <span>{selectedBlockData.blockType}</span>
                  </div>
                  <div className="io-grid">
                    <div>
	                      <strong>输入</strong>
                      {selectedBlockData.inputs.map((item) => (
                        <small key={item}>{item}</small>
                      ))}
                    </div>
                    <div>
	                      <strong>输出</strong>
                      {selectedBlockData.outputs.map((item) => (
                        <small key={item}>{item}</small>
                      ))}
                    </div>
                  </div>
                  {selectedBlockLoops.length ? (
                    <div className="loop-membership-list">
                      {selectedBlockLoops.map((loopPolicy) => (
                        <button
                          key={loopPolicy.id}
                          type="button"
                          className={clsx(loopPolicy.id === activeLoopId && 'is-active')}
                          onClick={() => selectLoop(loopPolicy.id)}
                        >
                          <span>{loopTypeLabels[loopPolicy.type]}</span>
                          <strong>{loopPolicy.label}</strong>
                        </button>
                      ))}
                    </div>
                  ) : null}
                </>
              ) : null}
            </section>

            {selectedLoop ? (
              <section className="config-section loop-config-section">
                <div className="section-heading">
	                  <h4>循环策略</h4>
                  <p>{selectedLoop.label}</p>
                </div>
                <div className="loop-policy-detail">
                  <div>
	                    <span>类型</span>
                    <strong>{loopTypeLabels[selectedLoop.type]}</strong>
                  </div>
                  <div>
	                    <span>最大轮数</span>
                    <strong>{selectedLoop.maxIterations}</strong>
                  </div>
                  <div>
	                    <span>入口</span>
                    <strong>{blockById.get(selectedLoop.entryBlockId)?.label ?? selectedLoop.entryBlockId}</strong>
                  </div>
                  <div>
	                    <span>出口</span>
                    <strong>{blockById.get(selectedLoop.exitBlockId)?.label ?? selectedLoop.exitBlockId}</strong>
                  </div>
                </div>
                <div className="loop-rules">
                  <div>
	                    <strong>退出条件</strong>
                    <small>{selectedLoop.exitCriteria}</small>
                  </div>
                  <div>
	                    <strong>失败条件</strong>
                    <small>{selectedLoop.failureCriteria}</small>
                  </div>
                  <div>
	                    <strong>变体策略</strong>
                    <small>{selectedLoop.variationStrategy}</small>
                  </div>
                  <div>
	                    <strong>回滚策略</strong>
                    <small>{selectedLoop.rollbackPolicy}</small>
                  </div>
                </div>
                <div className="loop-param-columns">
                  <div>
	                    <strong>Agent 可修改</strong>
                    {selectedLoop.agentEditableParams.map((item) => (
                      <small key={item}>{item}</small>
                    ))}
                  </div>
                  <div>
	                    <strong>冻结参数</strong>
                    {selectedLoop.frozenParams.map((item) => (
                      <small key={item}>{item}</small>
                    ))}
                  </div>
                </div>
              </section>
            ) : null}

            {selectedPlan ? (
              <section className="config-section">
                <div className="section-heading">
	                  <h4>Agent 管理的决策</h4>
	                  <p>这些值由 Block Agent 选择，除非作用域指令修改本地计划。</p>
                </div>
                <div className="decision-list">
                  {selectedPlan.managedParams.map((param) => (
                    <div key={`${param.key}-${String(param.value)}`} className="decision-item">
                      <strong>{param.key}</strong>
                      <code>{String(param.value)}</code>
                      <small>{param.reason}</small>
                    </div>
                  ))}
                </div>
              </section>
            ) : null}

            {selectedPlan ? (
              <section className="config-section">
                <div className="section-heading">
	                  <h4>失败处理计划</h4>
	                  <p>当前 Block 可用的本地修复路径。</p>
                </div>
                <div className="failure-list">
                  {selectedPlan.failurePlan.map((item) => (
                    <small key={item}>{item}</small>
                  ))}
                </div>
              </section>
            ) : null}

            <section className="config-section">
              <div className="section-heading">
	                <h4>连接逻辑</h4>
	                <p>语义边会作为 runbook 控制逻辑保留。</p>
              </div>
              <div className="edge-editor-list">
	                {connectedEdges.length === 0 ? <small>当前选择没有连接边。</small> : null}
                {connectedEdges.map((edge) => (
                  <div className="edge-editor readonly-edge" key={edge.id}>
                    <div>
                      <strong>
                        {edge.source} <ChevronRight size={12} /> {edge.target}
                      </strong>
                      <small>{edge.condition ?? 'No condition'}</small>
                    </div>
                    <span>{edgeKindLabels[edge.kind]}</span>
                  </div>
                ))}
              </div>
            </section>

            {blockEvents.slice(0, 3).map((eventItem) => (
              <div key={eventItem.id} className="stage-event">
                <strong>{eventItem.message}</strong>
                <small>{eventItem.diff ?? eventItem.detail}</small>
              </div>
            ))}
          </div>
        ) : null}

        {inspectorTab === 'directive' ? (
          <div className="inspector-scroll">
            <section className="api-intro">
              <h4>Scoped Directive</h4>
              <p>Write a local instruction for the selected workflow, block, step, or instruction. The backend compiler previews the affected scope.</p>
            </section>
            <section className="config-section">
              <div className="section-heading">
                <h4>Current Scope</h4>
                <p>{selectedInstruction?.title ?? selectedStep?.title ?? selectedLoop?.label ?? selectedBlockData?.label ?? activePlanner.title}</p>
              </div>
              <label className="field">
                <span>Directive</span>
                <textarea
                  value={directiveText}
                  onChange={(eventItem) => setDirectiveText(eventItem.target.value)}
                  placeholder="Example: keep this deploy step local-only and avoid Docker."
                />
              </label>
              <button className="directive-action" type="button" onClick={applyDirective}>
                Apply Directive
              </button>
            </section>
            <div className="directive-list">
              {directives.length === 0 ? <small>No directives applied yet.</small> : null}
              {directives.map((directive) => (
                <article key={directive.id} className="directive-item">
                  <div>
                    <strong>{directive.scope}</strong>
                    <small>{directive.createdAt}</small>
                  </div>
                  <p>{directive.text}</p>
                  {directive.diffPreview.map((item) => (
                    <code key={item}>{item}</code>
                  ))}
                </article>
              ))}
            </div>
          </div>
        ) : null}

        {inspectorTab === 'api' ? (
          <div className="inspector-scroll">
            <section className="api-intro">
              <h4>Backend adapter boundary</h4>
              <p>Planner and runner use the backend runtime boundary for REST, WebSocket, shell, Kubernetes, Python, and internal adapters.</p>
              <pre>{`interface RunbookBackendPort {
  plan(prompt): Promise<{ planner: PlannerResult, graph: WorkflowGraph }>
  patchDirective(scope, targetId, text): Promise<PlanDiff>
  patchLoopPolicy(loopId, policy): Promise<WorkflowLoopPolicy>
  createRun({ graph, branchId }): Promise<RunSummary>
  subscribeToRun(runId): EventStream<ExecutionEvent & { loopId?: string }>
}`}</pre>
            </section>
            <div className="contract-list">
              {apiContracts.map((contract) => (
                <article key={`${contract.method}-${contract.path}`} className="contract-item">
                  <div>
                    <span className={clsx('method', contract.method.toLowerCase())}>{contract.method}</span>
                    <strong>{contract.name}</strong>
                  </div>
                  <code>{contract.path}</code>
                  <p>{contract.description}</p>
                  <small>request: {contract.request}</small>
                  <small>response: {contract.response}</small>
                </article>
              ))}
            </div>
          </div>
        ) : null}

        {inspectorTab === 'debug' ? (
          <div className="inspector-scroll debug-scroll">
            <section className="api-intro">
              <h4>Agent Prompt Trace</h4>
              <p>
                {activeBlockId ? `${visibleDebugTraces.length} trace records for ${blockById.get(activeBlockId)?.label ?? activeBlockId}.` : `${visibleDebugTraces.length} trace records across planner, block agents, worker, critic, repair, and reporter calls.`}
              </p>
            </section>
            <div className="debug-trace-list">
              {visibleDebugTraces.length === 0 ? <small>No agent prompt trace yet. Generate or run a workflow to collect prompts.</small> : null}
              {visibleDebugTraces.map((trace, index) => (
                <article key={`${trace.id}-${trace.phase}-${index}`} className={clsx('debug-trace-item', trace.phase)}>
                  <header>
                    <div>
                      <strong>{trace.agent}</strong>
                      <small>{trace.task}</small>
                    </div>
                    <span>{trace.phase}</span>
                  </header>
                  <div className="debug-meta-grid">
                    <div>
                      <span>Provider</span>
                      <strong>{trace.provider ?? 'unknown'}</strong>
                    </div>
                    <div>
                      <span>Model</span>
                      <strong>{trace.model ?? 'disabled'}</strong>
                    </div>
                    <div>
                      <span>Stage</span>
                      <strong>{trace.stage ?? trace.stageId ?? 'plan'}</strong>
                    </div>
                    <div>
                      <span>Status</span>
                      <strong>{trace.status ?? trace.phase}</strong>
                    </div>
                  </div>
                  {trace.reason ? <p>{trace.reason}</p> : null}
                  {trace.error ? <p className="trace-error-copy">{trace.error}</p> : null}
                  <div className="prompt-message-list">
                    {trace.messages.map((promptMessage, messageIndex) => (
                      <div key={`${trace.id}-${promptMessage.role}-${messageIndex}`} className="prompt-message">
                        <span>{promptMessage.role}</span>
                        <pre>{promptMessage.content}</pre>
                      </div>
                    ))}
                  </div>
                  <details>
                    <summary>Payload</summary>
                    <pre>{formatTraceValue(trace.payload)}</pre>
                  </details>
                  <details>
                    <summary>Schema Hint</summary>
                    <pre>{formatTraceValue(trace.schemaHint)}</pre>
                  </details>
                  {trace.rawResponse ? (
                    <details>
                      <summary>Raw Response</summary>
                      <pre>{trace.rawResponse}</pre>
                    </details>
                  ) : null}
                  {trace.parsedResponse !== undefined ? (
                    <details>
                      <summary>Parsed Response</summary>
                      <pre>{formatTraceValue(trace.parsedResponse)}</pre>
                    </details>
                  ) : null}
                </article>
              ))}
            </div>
          </div>
        ) : null}

        {inspectorTab === 'tests' ? (
          <div className="inspector-scroll">
            <section className="api-intro">
              <h4>Frontend test cases</h4>
              <p>Cases target planner generation, runbook drilldown, backend execution, semantic branches, retry diffs, and rollback paths.</p>
            </section>
            <div className="test-list">
              {appTestCases.map((testCase) => (
                <article key={testCase.id} className="test-item">
                  <div>
                    <FlaskConical size={15} />
                    <strong>{testCase.title}</strong>
                  </div>
                  <p>{testCase.assertion}</p>
                  {testCase.steps.map((stepItem) => (
                    <small key={stepItem}>
                      <ChevronRight size={12} />
                      {stepItem}
                    </small>
                  ))}
                  <button type="button" onClick={() => loadTestCase(testCase)}>
                    Load Case
                  </button>
                </article>
              ))}
            </div>
          </div>
        ) : null}
      </aside>
    </div>
  )
}
