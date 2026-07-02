import { describe, expect, it } from 'vitest'
import { plannerCases, scenarios } from '../data/presets'
import {
  buildFocusedRetryTimeline,
  buildFocusedWorkflowRetryTimeline,
  buildRunTimeline,
  buildWorkflowRunTimeline,
  hydratedDefaultConfig,
} from './workflowPreviewApi'
import { buildBlockAgentPlan } from './workflowBlockPlans'
import { buildPlannerResult } from './workflowPlannerPreview'

describe('workflow preview timeline', () => {
  it('emits an error, retry diff, and recovered stage for every scenario', () => {
    for (const scenario of scenarios) {
      const config = hydratedDefaultConfig(scenario)
      const events = buildRunTimeline(config, scenario, `run-${scenario.id}`)
      const error = events.find((event) => event.kind === 'error')
      const retry = events.find((event) => event.kind === 'retry')
      const recovered = events.find(
        (event) => event.stageId === scenario.failureStage && event.kind === 'stage-complete' && event.attempt === 2,
      )

      expect(error?.stageId).toBe(scenario.failureStage)
      expect(retry?.diff).toBeTruthy()
      expect(recovered?.message.toLowerCase()).toContain('recovered')
    }
  })

  it('keeps manual retry scoped to the failed stage', () => {
    const scenario = scenarios[0]
    const config = hydratedDefaultConfig(scenario)
    const retryEvents = buildFocusedRetryTimeline(config, scenario, scenario.failureStage)

    expect(retryEvents).toHaveLength(2)
    expect(retryEvents.every((event) => event.stageId === scenario.failureStage)).toBe(true)
    expect(retryEvents[0].diff).toContain('kvCache')
  })

  it('planner emits executable workflow graphs with semantic branches', () => {
    const plans = plannerCases.map((plannerCase) => buildPlannerResult(plannerCase.prompt, plannerCase.id))
    const allBlockTypes = new Set(plans.flatMap((plan) => plan.graph.blocks.map((block) => block.type)))
    const allEdgeKinds = new Set(plans.flatMap((plan) => plan.graph.edges.map((edge) => edge.kind)))

    expect([...allBlockTypes]).toEqual(
      expect.arrayContaining([
        'intent-parser',
        'hardware-probe',
        'model-selector',
        'model-download',
        'model-validate',
        'format-convert',
        'quantize-optimize',
        'runtime-selector',
        'service-deploy',
        'health-check',
        'inference-call',
        'smoke-test',
        'api-compat-test',
        'latency-benchmark',
        'throughput-benchmark',
        'quality-eval',
        'optimize-loop',
        'rollback-policy',
        'human-approval',
        'final-report',
      ]),
    )
    expect([...allEdgeKinds]).toEqual(
      expect.arrayContaining(['normal', 'condition', 'error', 'retry', 'rollback', 'parallel', 'human-approval']),
    )
    expect(plans.every((plan) => plan.graph.loops.length > 0)).toBe(true)
    expect(
      plans
        .flatMap((plan) => plan.graph.loops)
        .every(
          (loopPolicy) =>
            loopPolicy.includedBlockIds.length > 0 &&
            loopPolicy.maxIterations > 0 &&
            loopPolicy.agentEditableParams.length > 0 &&
            loopPolicy.frozenParams.length > 0,
        ),
    ).toBe(true)
  })

  it('workflow timelines emit failed block, retry diff, and recovery for every planner case', () => {
    for (const plannerCase of plannerCases) {
      const plan = buildPlannerResult(plannerCase.prompt, plannerCase.id)
      const events = buildWorkflowRunTimeline(plan.graph, plan, `run-${plannerCase.id}`)
      const error = events.find((event) => event.kind === 'error')
      const retry = events.find((event) => event.kind === 'retry')
      const recovered = events.find(
        (event) => event.stageId === plan.graph.failureBlockId && event.kind === 'stage-complete' && event.attempt === 2,
      )

      expect(error?.stageId).toBe(plan.graph.failureBlockId)
      expect(retry?.diff).toBeTruthy()
      expect(recovered?.message.toLowerCase()).toContain('recovered')
    }
  })

  it('keeps manual workflow retry scoped to the failed block', () => {
    const plan = buildPlannerResult(plannerCases[3].prompt, plannerCases[3].id)
    const retryEvents = buildFocusedWorkflowRetryTimeline(plan.graph, plan, plan.graph.failureBlockId)

    expect(retryEvents).toHaveLength(2)
    expect(retryEvents.every((event) => event.stageId === plan.graph.failureBlockId)).toBe(true)
    expect(retryEvents[0].diff).toContain('quantization')
  })

  it('creates block agent plans with steps and inspectable instructions', () => {
    const plan = buildPlannerResult(plannerCases[0].prompt, plannerCases[0].id)
    const deployBlock = plan.graph.blocks.find((block) => block.type === 'service-deploy')
    expect(deployBlock).toBeTruthy()

    const blockData = {
      blockId: deployBlock!.id,
      blockType: deployBlock!.type,
      label: deployBlock!.label ?? 'Service Deploy',
      category: 'deploy' as const,
      description: 'Deploy endpoint',
      adapter: deployBlock!.adapter ?? 'kubernetes',
      inputs: ['runtime plan'],
      outputs: ['endpoint ref'],
      params: deployBlock!.params ?? {},
      status: 'idle' as const,
      attempt: 0,
      selected: true,
      summary: 'Deploy endpoint',
    }
    const blockPlan = buildBlockAgentPlan(deployBlock!, blockData, plan.graph, plan)

    expect(blockPlan.steps.length).toBeGreaterThanOrEqual(3)
    expect(blockPlan.managedParams.some((param) => param.ownership === 'agent-managed')).toBe(true)
    expect(blockPlan.steps.flatMap((step) => step.instructions).some((item) => item.commandTemplate)).toBe(true)
  })
})
