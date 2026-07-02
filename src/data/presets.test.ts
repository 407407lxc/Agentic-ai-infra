import { describe, expect, it } from 'vitest'
import {
  apiContracts,
  appTestCases,
  configSections,
  plannerCases,
  scenarios,
  stageDefinitions,
  workflowBlockDefinitions,
} from './presets'

describe('infra presets', () => {
  it('defines unique stages and complete scenario failure targets', () => {
    const stageIds = new Set(stageDefinitions.map((stage) => stage.id))

    expect(stageIds.size).toBe(stageDefinitions.length)
    expect(stageDefinitions.length).toBeGreaterThanOrEqual(10)
    expect(scenarios.every((scenario) => stageIds.has(scenario.failureStage))).toBe(true)
  })

  it('reserves backend interfaces for runs, retries, artifacts, and event streaming', () => {
    const contractNames = apiContracts.map((contract) => contract.name)

    expect(contractNames).toContain('PlanWorkflow')
    expect(contractNames).toContain('CreateWorkflowRun')
    expect(contractNames).toContain('RetryFailedBlock')
    expect(contractNames).toContain('PatchLoopPolicy')
    expect(contractNames).toContain('ListArtifacts')
    expect(apiContracts.some((contract) => contract.method === 'WS')).toBe(true)
  })

  it('covers model, training, finetuning, inference, and optimization controls', () => {
    const sectionIds = configSections.map((section) => section.id)

    expect(sectionIds).toEqual(expect.arrayContaining(['model', 'training', 'finetuning', 'inference', 'optimization']))
    expect(appTestCases.length).toBeGreaterThanOrEqual(4)
  })

  it('defines a workflow block palette for the model deployment lifecycle', () => {
    const blockTypes = workflowBlockDefinitions.map((definition) => definition.type)

    expect(blockTypes).toEqual(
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
        'final-report',
      ]),
    )
    expect(workflowBlockDefinitions.every((definition) => definition.params.length > 0)).toBe(true)
  })

  it('ships the four required planner cases', () => {
    const caseIds = plannerCases.map((plannerCase) => plannerCase.id)

    expect(caseIds).toEqual(
      expect.arrayContaining(['local-7b-low-vram', 'vllm-throughput', 'llamacpp-gguf-fallback', 'tensorrt-rollback']),
    )
    expect(appTestCases.map((testCase) => testCase.scenarioId)).toEqual(expect.arrayContaining(caseIds))
  })
})
