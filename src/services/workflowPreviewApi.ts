import { defaultConfig, scenarios, stageDefinitions, workflowBlockDefinitions } from '../data/presets'
import type {
  ExecutionEvent,
  InfraConfig,
  PlannerResult,
  RunSummary,
  Scenario,
  StageId,
  StageRuntime,
  WorkflowBlockSpec,
  WorkflowGraph,
} from '../types'

const stageById = new Map(stageDefinitions.map((stage) => [stage.id, stage]))
const workflowDefinitionByType = new Map(workflowBlockDefinitions.map((definition) => [definition.type, definition]))

export interface RunRequest {
  scenarioId: string
  config: InfraConfig
  branchId: string
}

export interface RunEventSubscription {
  unsubscribe: () => void
}

export interface InfraBackendPort {
  createRun: (request: RunRequest) => Promise<RunSummary>
  getRunTimeline: (runId: string, config: InfraConfig, scenario: Scenario) => Promise<ExecutionEvent[]>
  subscribeToRun: (
    runId: string,
    events: ExecutionEvent[],
    onEvent: (event: ExecutionEvent) => void,
    onComplete: () => void,
  ) => RunEventSubscription
}

function stamp(offsetMs: number, startMs: number) {
  return new Date(startMs + offsetMs).toLocaleTimeString('zh-CN', { hour12: false })
}

function event(
  runId: string,
  index: number,
  startMs: number,
  stageId: StageId,
  kind: ExecutionEvent['kind'],
  attempt: number,
  message: string,
  detail: string,
  diff?: string,
  metrics?: ExecutionEvent['metrics'],
): ExecutionEvent {
  const stage = stageById.get(stageId)

  return {
    id: `${runId}-${String(index).padStart(2, '0')}-${kind}`,
    runId,
    stageId,
    stage: stage?.shortLabel ?? stageId,
    kind,
    attempt,
    message,
    detail,
    diff,
    metrics,
    timestamp: stamp(index * 1400, startMs),
  }
}

function failureCopy(stageId: StageId, config: InfraConfig, scenario: Scenario) {
  const common = {
    retry: scenario.retryStrategy,
    metrics: {
      retryBudgetLeft: Math.max(config.optimization.retryBudget - 1, 0),
      loop: 1,
    },
  }

  if (stageId === 'inference') {
    return {
      error: 'p95 latency exceeded SLO during synthetic traffic replay.',
      detail: `${config.inference.framework} reported ${config.inference.targetLatencyMs + 96} ms p95 with cache fragmentation and queue spikes.`,
      diff: `kvCache: ${config.inference.kvCache} -> prefix cache; max batched tokens: 8192 -> 4096; warmup traces: off -> on`,
      ...common,
    }
  }

  if (stageId === 'finetune') {
    return {
      error: 'Safety gate failed after adapter merge.',
      detail: `${config.finetuning.method} improved tool recall, but unsafe shell suggestions exceeded policy threshold.`,
      diff: `adapterRank: ${config.finetuning.adapterRank} -> ${Math.max(config.finetuning.adapterRank / 2, 8)}; datasetMix: add policy examples; evalGate: safety first`,
      ...common,
    }
  }

  if (stageId === 'train') {
    return {
      error: 'CUDA out of memory while compiling the first distributed training step.',
      detail: `${config.training.framework} with seqLen ${config.training.sequenceLength} and batch ${config.training.batchSize} exceeded ${config.training.gpuProfile}.`,
      diff: `sequenceLength: ${config.training.sequenceLength} -> ${Math.max(config.training.sequenceLength / 2, 1024)}; framework: ${config.training.framework} -> DeepSpeed ZeRO-3; activation checkpointing: off -> on`,
      ...common,
    }
  }

  if (stageId === 'evaluate') {
    return {
      error: 'Quality regression detected under quantized serving candidate.',
      detail: `Throughput improved, but ${config.inference.quantization} dropped the internal quality gate below acceptance.`,
      diff: `quantization: ${config.inference.quantization} -> none; keep scheduler: continuous batching; rerun quality gate`,
      ...common,
    }
  }

  return {
    error: 'Validation failed for this stage.',
    detail: scenario.risk,
    diff: scenario.retryStrategy,
    ...common,
  }
}

export function createInitialStageRuntime(): Record<StageId, StageRuntime> {
  return stageDefinitions.reduce(
    (acc, stage) => {
      acc[stage.id] = { status: 'idle', attempt: 0, lastMessage: 'Waiting' }
      return acc
    },
    {} as Record<StageId, StageRuntime>,
  )
}

export function mergeScenarioConfig(config: InfraConfig, scenario: Scenario): InfraConfig {
  return {
    orchestration: { ...config.orchestration, ...scenario.configPatch.orchestration },
    model: { ...config.model, ...scenario.configPatch.model },
    training: { ...config.training, ...scenario.configPatch.training },
    finetuning: { ...config.finetuning, ...scenario.configPatch.finetuning },
    inference: { ...config.inference, ...scenario.configPatch.inference },
    optimization: { ...config.optimization, ...scenario.configPatch.optimization },
  }
}

export function buildRunTimeline(config: InfraConfig, scenario: Scenario, runId = 'preview-run', startMs = 1760000000000) {
  const orderedStages = stageDefinitions.map((stage) => stage.id)
  const events: ExecutionEvent[] = []
  let index = 0

  for (const stageId of orderedStages) {
    const stage = stageById.get(stageId)
    const stageLabel = stage?.shortLabel ?? stageId

    events.push(
      event(
        runId,
        index++,
        startMs,
        stageId,
        'stage-start',
        1,
        `${stageLabel} started`,
        `Agent picked preset: ${stage?.presets[0] ?? 'default'}.`,
      ),
    )

    if (stageId === 'decompose') {
      events.push(
        event(
          runId,
          index++,
          startMs,
          stageId,
          'api',
          1,
          'Reserved task graph API',
          'Frontend would POST graph edits and receive backend DAG revisions here.',
          'POST /api/infra/runs -> run manifest with nodes, edges, and branchId',
        ),
      )
    }

    if (stageId === scenario.failureStage) {
      const copy = failureCopy(stageId, config, scenario)

      events.push(
        event(
          runId,
          index++,
          startMs,
          stageId,
          'error',
          1,
          copy.error,
          copy.detail,
          undefined,
          copy.metrics,
        ),
      )
      events.push(
        event(
          runId,
          index++,
          startMs,
          stageId,
          'retry',
          2,
          'Retry accepted with config diff',
          copy.retry,
          copy.diff,
          { retryBudgetLeft: copy.metrics.retryBudgetLeft, attempt: 2 },
        ),
      )
      events.push(
        event(
          runId,
          index++,
          startMs,
          stageId,
          'stage-complete',
          2,
          `${stageLabel} recovered`,
          'Retry passed the stage gate and produced updated artifacts.',
          copy.diff,
        ),
      )
      continue
    }

    if (stageId === 'evaluate') {
      events.push(
        event(
          runId,
          index++,
          startMs,
          stageId,
          'metric',
          1,
          'Scorecard updated',
          'Quality, latency, throughput, and cost metrics were normalized for comparison.',
          undefined,
          {
            quality: 0.84,
            p95LatencyMs: config.inference.targetLatencyMs + 18,
            throughputTps: config.inference.maxThroughputTps,
          },
        ),
      )
    }

    if (stageId === 'optimize') {
      events.push(
        event(
          runId,
          index++,
          startMs,
          stageId,
          'metric',
          1,
          'Optimization candidates ranked',
          `${config.optimization.loops} loop budget with ${config.optimization.searchStrategy}.`,
          undefined,
          {
            candidates: Math.max(config.optimization.loops * 3, 3),
            bestImprovement: '18%',
          },
        ),
      )
    }

    events.push(
      event(
        runId,
        index++,
        startMs,
        stageId,
        'stage-complete',
        1,
        `${stageLabel} complete`,
        `${stage?.interfaceName ?? 'StageContract'} emitted ${stage?.outputs.join(', ') ?? 'artifacts'}.`,
      ),
    )
  }

  return events
}

export function buildFocusedRetryTimeline(
  config: InfraConfig,
  scenario: Scenario,
  stageId: StageId,
  runId = 'manual-retry',
  startMs = Date.now(),
) {
  const copy = failureCopy(stageId, config, scenario)
  const stage = stageById.get(stageId)

  return [
    event(runId, 0, startMs, stageId, 'retry', 2, 'Manual retry requested', copy.retry, copy.diff, {
      retryBudgetLeft: copy.metrics.retryBudgetLeft,
    }),
    event(
      runId,
      1,
      startMs,
      stageId,
      'stage-complete',
      2,
      `${stage?.shortLabel ?? stageId} recovered`,
      'Manual retry completed in preview adapter.',
      copy.diff,
    ),
  ]
}

export const workflowPreviewApi: InfraBackendPort = {
  async createRun(request) {
    return {
      id: `run-${request.scenarioId}-${Date.now().toString(36)}`,
      scenarioId: request.scenarioId,
      createdAt: new Date().toISOString(),
      status: 'queued',
    }
  },
  async getRunTimeline(runId, config, scenario) {
    return buildRunTimeline(config, scenario, runId, Date.now())
  },
  subscribeToRun(runId, events, onEvent, onComplete) {
    let cursor = 0
    const timer = window.setInterval(() => {
      const next = events[cursor]
      if (!next) {
        window.clearInterval(timer)
        onComplete()
        return
      }
      onEvent({ ...next, runId })
      cursor += 1
    }, 760)

    return {
      unsubscribe: () => window.clearInterval(timer),
    }
  },
}

export interface WorkflowRunRequest {
  prompt: string
  planner: PlannerResult
  graph: WorkflowGraph
  branchId: string
}

export interface WorkflowBackendPort {
  createRun: (request: WorkflowRunRequest) => Promise<RunSummary>
  getRunTimeline: (runId: string, graph: WorkflowGraph, planner: PlannerResult) => Promise<ExecutionEvent[]>
  subscribeToRun: (
    runId: string,
    events: ExecutionEvent[],
    onEvent: (event: ExecutionEvent) => void,
    onComplete: () => void,
  ) => RunEventSubscription
}

function workflowEvent(
  runId: string,
  index: number,
  startMs: number,
  block: WorkflowBlockSpec,
  kind: ExecutionEvent['kind'],
  attempt: number,
  message: string,
  detail: string,
  diff?: string,
  metrics?: ExecutionEvent['metrics'],
): ExecutionEvent {
  const definition = workflowDefinitionByType.get(block.type)

  return {
    id: `${runId}-${String(index).padStart(2, '0')}-${block.id}-${kind}`,
    runId,
    stageId: block.id,
    stage: block.label ?? definition?.label ?? block.id,
    kind,
    attempt,
    message,
    detail,
    diff,
    metrics,
    timestamp: stamp(index * 1400, startMs),
  }
}

function orderedWorkflowBlocks(graph: WorkflowGraph) {
  return [...graph.blocks].sort((left, right) => left.position.x - right.position.x || left.position.y - right.position.y)
}

interface WorkflowFailureCopy {
  error: string
  detail: string
  diff: string
  retry: string
  metrics: Record<string, string | number>
}

function workflowFailureCopy(block: WorkflowBlockSpec, graph: WorkflowGraph, planner: PlannerResult): WorkflowFailureCopy {
  const label = block.label ?? workflowDefinitionByType.get(block.type)?.label ?? block.id
  const retryBudgetLeft = Math.max(Number(block.params?.retryBudget ?? 3) - 1, 0)

  if (block.type === 'latency-benchmark') {
    return {
      error: 'p95 latency exceeded the target during replay.',
      detail: `${label} measured ${Number(block.params?.targetP95Ms ?? 300) + 142} ms p95 with cache fragmentation and long prompts.`,
      diff: 'maxModelLength: 32768 -> 16384; kvCache: PagedAttention -> prefix cache; max batched tokens: 8192 -> 4096',
      retry: graph.retryStrategy,
      metrics: { retryBudgetLeft, p95Ms: Number(block.params?.targetP95Ms ?? 300) + 142, attempt: 2 },
    }
  }

  if (block.type === 'throughput-benchmark') {
    return {
      error: 'Throughput missed the target tokens per second.',
      detail: `${label} reached ${Math.round(Number(block.params?.targetTps ?? 2400) * 0.72)} tok/s, below the planned ${block.params?.targetTps ?? 2400} tok/s.`,
      diff: 'max batched tokens: 8192 -> 16384; scheduler delay: 0ms -> 6ms; prefix cache: off -> on',
      retry: graph.retryStrategy,
      metrics: { retryBudgetLeft, targetTps: Number(block.params?.targetTps ?? 2400), attempt: 2 },
    }
  }

  if (block.type === 'health-check') {
    return {
      error: 'Endpoint health check failed while loading the model.',
      detail: 'The preview runner detected a CUDA/runtime mismatch or a context length that exceeded available memory.',
      diff: 'framework: vLLM -> llama.cpp; maxModelLength: 32768 -> 8192; target: Docker -> local process',
      retry: graph.retryStrategy,
      metrics: { retryBudgetLeft, timeoutSec: Number(block.params?.timeoutSec ?? 120), attempt: 2 },
    }
  }

  if (block.type === 'quality-eval') {
    return {
      error: 'Quality regression detected under optimized serving candidate.',
      detail: `${planner.title} improved performance, but the quality score fell below ${block.params?.minimumScore ?? 0.84}.`,
      diff: 'quantization: AWQ int4 -> SmoothQuant int8; engine: rebuild; keep scheduler changes; rerun regression suite',
      retry: graph.retryStrategy,
      metrics: { retryBudgetLeft, quality: 0.78, minimumScore: Number(block.params?.minimumScore ?? 0.84), attempt: 2 },
    }
  }

  return {
    error: 'Workflow block failed in the preview adapter.',
    detail: planner.risks[0] ?? 'The planner marked this block as the primary failure branch.',
    diff: graph.retryStrategy,
    retry: graph.retryStrategy,
    metrics: { retryBudgetLeft, attempt: 2 },
  }
}

export function createInitialWorkflowRuntime(blocks: WorkflowBlockSpec[]): Record<string, StageRuntime> {
  return blocks.reduce(
    (acc, block) => {
      acc[block.id] = { status: 'idle', attempt: 0, lastMessage: 'Waiting' }
      return acc
    },
    {} as Record<string, StageRuntime>,
  )
}

export function buildWorkflowRunTimeline(
  graph: WorkflowGraph,
  planner: PlannerResult,
  runId = 'preview-workflow-run',
  startMs = 1760000000000,
) {
  const events: ExecutionEvent[] = []
  let index = 0

  for (const block of orderedWorkflowBlocks(graph)) {
    const definition = workflowDefinitionByType.get(block.type)
    const adapter = block.adapter ?? definition?.adapter
    const label = block.label ?? definition?.label ?? block.id

    events.push(
      workflowEvent(
        runId,
        index++,
        startMs,
        block,
        'stage-start',
        1,
        `${label} started`,
        `Preview adapter prepared ${block.type} with ${Object.keys(block.params ?? {}).length} parameters.`,
      ),
    )

    if (adapter && adapter !== 'internal') {
      events.push(
        workflowEvent(
          runId,
          index++,
          startMs,
          block,
          'api',
          1,
          `${adapter} adapter boundary reserved`,
          'Frontend-only run records the future integration boundary without calling a real backend.',
          `${adapter} adapter -> preview event stream`,
        ),
      )
    }

    if (block.id === graph.failureBlockId) {
      const copy = workflowFailureCopy(block, graph, planner)

      events.push(workflowEvent(runId, index++, startMs, block, 'error', 1, copy.error, copy.detail, undefined, copy.metrics))
      events.push(
        workflowEvent(
          runId,
          index++,
          startMs,
          block,
          'retry',
          2,
          'Retry accepted with workflow diff',
          copy.retry,
          copy.diff,
          copy.metrics,
        ),
      )
      events.push(
        workflowEvent(
          runId,
          index++,
          startMs,
          block,
          'stage-complete',
          2,
          `${label} recovered`,
          'Retry passed the block gate and propagated updated parameters to downstream blocks.',
          copy.diff,
        ),
      )
      continue
    }

    if (block.type.includes('benchmark') || block.type.includes('eval') || block.type.includes('test')) {
      events.push(
        workflowEvent(
          runId,
          index++,
          startMs,
          block,
          'metric',
          1,
          'Metric snapshot captured',
          'Preview scorecard normalized latency, throughput, quality, and pass-rate signals for downstream gates.',
          undefined,
          {
            passRate: 0.96,
            p95Ms: Number(block.params?.targetP95Ms ?? 240) + 18,
            tps: Number(block.params?.targetTps ?? 2400),
          },
        ),
      )
    }

    if (block.type === 'final-report') {
      events.push(
        workflowEvent(
          runId,
          index++,
          startMs,
          block,
          'api',
          1,
          'Artifact manifest reserved',
          'The future backend would expose reports, logs, engine artifacts, replay bundles, and selected deployment config.',
          'GET /api/workflows/:runId/artifacts -> ArtifactRef[]',
        ),
      )
    }

    events.push(
      workflowEvent(
        runId,
        index++,
        startMs,
        block,
        'stage-complete',
        1,
        `${label} complete`,
        `${block.type} emitted ${planner.branches.length} branch summaries and downstream artifacts.`,
      ),
    )
  }

  return events
}

export function buildFocusedWorkflowRetryTimeline(
  graph: WorkflowGraph,
  planner: PlannerResult,
  blockId: string,
  runId = 'manual-workflow-retry',
  startMs = Date.now(),
) {
  const block = graph.blocks.find((item) => item.id === blockId) ?? graph.blocks.find((item) => item.id === graph.failureBlockId) ?? graph.blocks[0]
  const copy = workflowFailureCopy(block, graph, planner)

  return [
    workflowEvent(runId, 0, startMs, block, 'retry', 2, 'Manual retry requested', copy.retry, copy.diff, copy.metrics),
    workflowEvent(
      runId,
      1,
      startMs,
      block,
      'stage-complete',
      2,
      `${block.label ?? block.id} recovered`,
      'Manual retry completed in preview workflow adapter.',
      copy.diff,
    ),
  ]
}

export const workflowPreviewWorkflowApi: WorkflowBackendPort = {
  async createRun(request) {
    return {
      id: `run-${request.planner.id}-${Date.now().toString(36)}`,
      scenarioId: request.planner.id,
      createdAt: new Date().toISOString(),
      status: 'queued',
    }
  },
  async getRunTimeline(runId, graph, planner) {
    return buildWorkflowRunTimeline(graph, planner, runId, Date.now())
  },
  subscribeToRun(runId, events, onEvent, onComplete) {
    let cursor = 0
    const timer = window.setInterval(() => {
      const next = events[cursor]
      if (!next) {
        window.clearInterval(timer)
        onComplete()
        return
      }
      onEvent({ ...next, runId })
      cursor += 1
    }, 620)

    return {
      unsubscribe: () => window.clearInterval(timer),
    }
  },
}

export function getScenarioById(id: string) {
  return scenarios.find((scenario) => scenario.id === id) ?? scenarios[0]
}

export function hydratedDefaultConfig(scenario = scenarios[0]) {
  return mergeScenarioConfig(defaultConfig, scenario)
}
