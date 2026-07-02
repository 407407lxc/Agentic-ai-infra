import type {
  AgentInstruction,
  AgentStep,
  BlockAgentPlan,
  PlannerResult,
  WorkflowAdapter,
  WorkflowBlockData,
  WorkflowBlockSpec,
  WorkflowGraph,
  WorkflowParamValue,
} from '../types'

function valueOf(block: WorkflowBlockSpec, key: string, fallback: WorkflowParamValue) {
  return block.params?.[key] ?? fallback
}

function instruction(
  id: string,
  title: string,
  adapter: WorkflowAdapter,
  text: string,
  paramsUsed: string[],
  checks: string[],
  failureModes: string[],
  expectedOutput: string,
  commandTemplate?: string,
): AgentInstruction {
  return {
    id,
    title,
    adapter,
    instruction: text,
    paramsUsed,
    checks,
    failureModes,
    expectedOutput,
    commandTemplate,
  }
}

function step(
  id: string,
  title: string,
  purpose: string,
  adapter: WorkflowAdapter,
  text: string,
  paramsUsed: string[],
  checks: string[],
  failureModes: string[],
  expectedOutput: string,
  instructions: AgentInstruction[],
): AgentStep {
  return {
    id,
    title,
    purpose,
    adapter,
    instruction: text,
    paramsUsed,
    checks,
    failureModes,
    expectedOutput,
    editableByDirective: true,
    instructions,
  }
}

function managed(block: WorkflowBlockSpec, key: string, fallback: WorkflowParamValue, reason: string) {
  return {
    key,
    value: valueOf(block, key, fallback),
    ownership: 'agent-managed' as const,
    reason,
  }
}

function genericPlan(block: WorkflowBlockSpec, data: WorkflowBlockData, planner: PlannerResult): BlockAgentPlan {
  const label = data.label
  const adapter = data.adapter

  return {
    blockId: block.id,
    goal: `Complete ${label} and emit typed artifacts for downstream blocks.`,
    strategy: `Use the ${adapter} adapter boundary in safe preview mode, validate preconditions, run the key operation, and publish telemetry.`,
    assumptions: [
      `Planner case: ${planner.title}`,
      `Block category: ${data.category}`,
      `Inputs available: ${data.inputs.join(', ') || 'none'}`,
    ],
    managedParams: Object.entries(data.params)
      .slice(0, 4)
      .map(([key, value]) => ({
        key,
        value,
        ownership: 'agent-managed' as const,
        reason: 'Selected from planner constraints and block defaults.',
      })),
    steps: [
      step(
        `${block.id}-prepare`,
        'Prepare inputs',
        'Resolve required artifacts and parameter defaults.',
        adapter,
        'Collect upstream artifacts and normalize block parameters before execution.',
        Object.keys(data.params).slice(0, 4),
        ['required inputs are present', 'parameter schema is valid'],
        ['missing artifact', 'invalid parameter'],
        `${label}InputBundle`,
        [
          instruction(
            `${block.id}-prepare-inputs`,
            'Build input bundle',
            adapter,
            'Map upstream artifact references to adapter-ready input fields.',
            Object.keys(data.params).slice(0, 4),
            ['all required input ports are satisfied'],
            ['missing upstream artifact'],
            'InputBundle',
          ),
        ],
      ),
      step(
        `${block.id}-execute`,
        'Execute adapter operation',
        'Run the core capability behind this block.',
        adapter,
        'Call the block adapter with normalized params and collect logs, metrics, and artifacts.',
        Object.keys(data.params).slice(0, 5),
        ['adapter call returns a structured result', 'telemetry is attached'],
        ['adapter timeout', 'runtime error'],
        data.outputs[0] ?? 'BlockResult',
        [
          instruction(
            `${block.id}-adapter-call`,
            'Adapter call',
            adapter,
            'Execute the preview adapter call and record the future integration boundary.',
            Object.keys(data.params).slice(0, 5),
            ['adapter preview returns success or typed error'],
            ['adapter timeout', 'typed error'],
            data.outputs[0] ?? 'BlockResult',
          ),
        ],
      ),
      step(
        `${block.id}-publish`,
        'Publish artifacts',
        'Emit typed outputs for downstream workflow blocks.',
        'rest',
        'Publish result metadata, artifact references, metrics, and replay information.',
        [],
        ['output artifact type matches contract', 'run event is stored'],
        ['artifact write failure'],
        data.outputs.join(', ') || 'ArtifactRef',
        [
          instruction(
            `${block.id}-emit-result`,
            'Emit result event',
            'rest',
            'Append a block-complete event with artifact references and metric snapshots.',
            [],
            ['event is linked to runId and blockId'],
            ['event stream unavailable'],
            'ExecutionEvent',
          ),
        ],
      ),
    ],
    failurePlan: ['Emit typed ErrorTrace', 'Ask diagnoser agent for patch candidates', 'Apply scoped directive or retry policy if approved'],
  }
}

function deployPlan(block: WorkflowBlockSpec, data: WorkflowBlockData, planner: PlannerResult): BlockAgentPlan {
  const target = String(valueOf(block, 'target', 'Docker'))
  const port = String(valueOf(block, 'port', 8000))

  return {
    blockId: block.id,
    goal: 'Start an inference endpoint that can be called by downstream tests.',
    strategy: `Prefer ${target}; keep launch parameters conservative unless the user directive requests throughput-first behavior.`,
    assumptions: [
      `Planner case: ${planner.title}`,
      `Endpoint port: ${port}`,
      `Runtime route is provided by upstream RuntimePlan.`,
    ],
    managedParams: [
      managed(block, 'target', target, 'Derived from user deployment preference and risk posture.'),
      managed(block, 'port', Number(port), 'Chosen to match OpenAI-compatible health and chat routes.'),
      managed(block, 'replicas', 1, 'Single replica is safer for local execution until scaling is approved.'),
      { key: 'host', value: '127.0.0.1', ownership: 'agent-managed', reason: 'Local-only exposure is safer until a human approves public access.' },
    ],
    steps: [
      step(
        `${block.id}-resolve-target`,
        'Resolve runtime target',
        'Decide whether this block should use local process, Docker, or Kubernetes execution.',
        'internal',
        'Use workflow constraints, user directives, and hardware profile to finalize the execution target.',
        ['target', 'replicas'],
        ['target is supported', 'dangerous exposure is gated'],
        ['unsupported target', 'approval required'],
        'DeploymentTarget',
        [
          instruction(
            `${block.id}-target-policy`,
            'Apply target policy',
            'internal',
            'Compile user directives into deployment target constraints before generating launch instructions.',
            ['target', 'replicas'],
            ['public exposure is not enabled without approval'],
            ['policy conflict'],
            'TargetPolicy',
          ),
        ],
      ),
      step(
        `${block.id}-derive-launch`,
        'Derive launch parameters',
        'Generate a launch config from RuntimePlan and HardwareProfile.',
        'python',
        'Derive memory-safe launch parameters and explain agent-managed defaults.',
        ['port', 'target', 'replicas'],
        ['estimated memory fits', 'port is valid'],
        ['OOM risk', 'invalid port'],
        'LaunchConfig',
        [
          instruction(
            `${block.id}-launch-template`,
            'Build launch command',
            'shell',
            'Render the runtime launch command from model path, runtime plan, and deployment target.',
            ['port', 'target'],
            ['command contains model path', 'command binds expected port'],
            ['missing model path', 'port occupied'],
            'CommandTemplate',
            'python -m vllm.entrypoints.openai.api_server --model {model_path} --host 127.0.0.1 --port {port} --dtype {dtype} --max-model-len {max_model_len}',
          ),
        ],
      ),
      step(
        `${block.id}-start-service`,
        'Start service',
        'Launch the endpoint and wait for the runtime process to accept traffic.',
        data.adapter,
        'Start the selected deployment target, stream logs, and attach process metadata to telemetry.',
        ['target', 'port', 'replicas'],
        ['process is running', 'port is listening'],
        ['port occupied', 'container start failed', 'model load timeout'],
        'EndpointRef',
        [
          instruction(
            `${block.id}-start-command`,
            'Execute start command',
            data.adapter,
            'Run the launch command in safe preview mode and capture stdout, stderr, and runtime metadata.',
            ['target', 'port'],
            ['startup event is emitted'],
            ['start timeout', 'runtime error'],
            'EndpointRef',
          ),
        ],
      ),
      step(
        `${block.id}-health-probe`,
        'Probe health endpoint',
        'Confirm model load and API readiness before downstream tests run.',
        'rest',
        'Poll the health endpoint until it returns a model list or a typed failure.',
        ['port'],
        ['/v1/models responds', 'model id matches selected model'],
        ['health timeout', 'schema mismatch'],
        'HealthyEndpointRef',
        [
          instruction(
            `${block.id}-probe-models`,
            'Call model list route',
            'rest',
            'Probe the OpenAI-compatible model list endpoint and normalize the response.',
            ['port'],
            ['HTTP 200', 'model id present'],
            ['connection refused', 'invalid schema'],
            'HealthCheckReport',
            'GET http://127.0.0.1:{port}/v1/models',
          ),
        ],
      ),
    ],
    failurePlan: [
      'OOM -> reduce max_model_len or switch fallback runtime',
      'Port occupied -> propose another local port',
      'Public exposure -> require human approval before binding 0.0.0.0',
    ],
  }
}

function benchmarkPlan(block: WorkflowBlockSpec, data: WorkflowBlockData, planner: PlannerResult): BlockAgentPlan {
  const target = valueOf(block, 'targetP95Ms', valueOf(block, 'targetTps', 'score target'))

  return {
    blockId: block.id,
    goal: `Measure ${data.label} and decide whether the workflow should continue, retry, or rollback.`,
    strategy: 'Run a bounded benchmark, normalize scorecards, and preserve enough traces for the optimizer agent.',
    assumptions: [`Planner case: ${planner.title}`, `Target threshold: ${target}`, 'EndpointRef is healthy before benchmark starts.'],
    managedParams: [
      ...Object.entries(data.params).map(([key, value]) => ({
        key,
        value,
        ownership: 'agent-managed' as const,
        reason: 'Benchmark parameter selected from planner case and risk target.',
      })),
      { key: 'sampleWindow', value: 'bounded 120s', ownership: 'system-derived', reason: 'Bounded sample window keeps preview runs fast.' },
    ],
    steps: [
      step(
        `${block.id}-prepare-suite`,
        'Prepare benchmark suite',
        'Select prompts, concurrency, duration, and acceptance thresholds.',
        'python',
        'Create a benchmark manifest from EndpointRef and planner constraints.',
        Object.keys(data.params),
        ['prompt set is non-empty', 'thresholds are numeric'],
        ['empty prompt set', 'invalid threshold'],
        'BenchmarkManifest',
        [
          instruction(
            `${block.id}-manifest`,
            'Build benchmark manifest',
            'python',
            'Generate a compact benchmark manifest for the preview runner.',
            Object.keys(data.params),
            ['manifest includes endpoint and thresholds'],
            ['missing endpoint'],
            'BenchmarkManifest',
          ),
        ],
      ),
      step(
        `${block.id}-run-suite`,
        'Run benchmark',
        'Collect scorecard metrics and raw traces.',
        'python',
        'Execute the preview benchmark and stream metric snapshots to the workflow event log.',
        Object.keys(data.params),
        ['metric event emitted', 'scorecard has pass/fail decision'],
        ['timeout', 'endpoint unavailable'],
        'BenchmarkReport',
        [
          instruction(
            `${block.id}-metric-stream`,
            'Stream metric snapshot',
            'websocket',
            'Emit p95, throughput, pass-rate, and cost proxy metrics during the run.',
            Object.keys(data.params),
            ['metric keys are normalized'],
            ['metric stream dropped'],
            'MetricEvent',
          ),
        ],
      ),
      step(
        `${block.id}-gate`,
        'Evaluate gate',
        'Convert benchmark result into continue, retry, or rollback decision.',
        'internal',
        'Compare scorecard against target threshold and create ErrorTrace or ConfigDiff if needed.',
        Object.keys(data.params),
        ['decision is one of pass/retry/rollback'],
        ['threshold miss', 'quality regression'],
        'GateDecision',
        [
          instruction(
            `${block.id}-decision`,
            'Create gate decision',
            'internal',
            'Generate a typed decision for downstream Optimize Loop or Final Report.',
            Object.keys(data.params),
            ['failure includes patch hint'],
            ['ambiguous result'],
            'GateDecision',
          ),
        ],
      ),
    ],
    failurePlan: ['Target miss -> send ErrorTrace to Optimize Loop', 'Quality regression -> route to Rollback Policy', 'Endpoint error -> retry Health Check first'],
  }
}

export function buildBlockAgentPlan(
  block: WorkflowBlockSpec,
  data: WorkflowBlockData,
  graph: WorkflowGraph,
  planner: PlannerResult,
): BlockAgentPlan {
  if (block.type === 'service-deploy') return deployPlan(block, data, planner)
  if (block.type.includes('benchmark') || block.type.includes('eval') || block.type.includes('test')) return benchmarkPlan(block, data, planner)

  const basePlan = genericPlan(block, data, planner)

  if (block.id === graph.failureBlockId) {
    return {
      ...basePlan,
      failurePlan: [graph.retryStrategy, ...basePlan.failurePlan],
    }
  }

  return basePlan
}
