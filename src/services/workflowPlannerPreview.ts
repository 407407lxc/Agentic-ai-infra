import { plannerCases, workflowBlockDefinitions } from '../data/presets'
import type {
  PlannerCase,
  PlannerResult,
  StageStatus,
  WorkflowBlockData,
  WorkflowBlockDefinition,
  WorkflowBlockSpec,
  WorkflowEdgeKind,
  WorkflowEdgeSpec,
  WorkflowGraph,
  WorkflowLoopPolicy,
  WorkflowParamValue,
  WorkflowParams,
} from '../types'

const blockDefinitionsByType = new Map(workflowBlockDefinitions.map((definition) => [definition.type, definition]))

function definitionFor(type: string): WorkflowBlockDefinition {
  const definition = blockDefinitionsByType.get(type)
  if (!definition) throw new Error(`Unknown workflow block type: ${type}`)
  return definition
}

function block(id: string, type: string, x: number, y: number, params: WorkflowParams = {}, label?: string): WorkflowBlockSpec {
  return {
    id,
    type,
    label,
    position: { x, y },
    params,
  }
}

function edge(
  source: string,
  target: string,
  kind: WorkflowEdgeKind = 'normal',
  label: string = kind,
  condition?: string,
): WorkflowEdgeSpec {
  return {
    id: `${source}-${target}-${kind}`,
    source,
    target,
    kind,
    label,
    condition,
  }
}

function loop(policy: WorkflowLoopPolicy): WorkflowLoopPolicy {
  return policy
}

function localLowVramGraph(): WorkflowGraph {
  return {
    failureBlockId: 'latency-benchmark',
    retryStrategy: 'Lower max model length, enable prefix cache, reduce batched tokens, and keep GGUF fallback warm.',
    expectedOutcome: 'Local Qwen 7B endpoint passes OpenAI compatibility with int4 memory recovery and p95 latency retry.',
    blocks: [
      block('intent-parser', 'intent-parser', 0, 80, {
        taskType: 'chat',
        apiTarget: 'OpenAI-compatible HTTP',
        qualityFloor: 0.82,
      }),
      block('hardware-probe', 'hardware-probe', 260, 80, {
        gpuProfile: '1 x RTX 3060 12GB',
        cuda: '12.1',
        diskGb: 160,
      }),
      block('model-selector', 'model-selector', 520, 20, {
        model: 'Qwen2.5-7B-Instruct',
        source: 'ModelScope',
        licenseGate: true,
      }),
      block('human-approval', 'human-approval', 520, 210, {
        reason: 'license risk',
        required: true,
      }),
      block('model-download', 'model-download', 790, 20, {
        cacheDir: '/models/qwen2.5-7b',
        resume: true,
        mirrorFallback: 'ModelScope -> Hugging Face',
      }),
      block('model-validate', 'model-validate', 1060, 20),
      block('quantize-optimize', 'quantize-optimize', 1320, 20, {
        quantization: 'AWQ int4',
        kvCache: 'PagedAttention',
        maxModelLength: 16384,
      }),
      block('format-convert-gguf', 'format-convert', 1320, 220, {
        targetFormat: 'GGUF',
        quantProfile: 'GGUF Q4_K_M',
      }, 'GGUF Fallback Convert'),
      block('runtime-selector', 'runtime-selector', 1580, 20, {
        framework: 'vLLM',
        servingMode: 'OpenAI-compatible HTTP',
        tensorParallel: 1,
      }),
      block('runtime-selector-llamacpp', 'runtime-selector', 1580, 220, {
        framework: 'llama.cpp',
        servingMode: 'OpenAI-compatible HTTP',
        tensorParallel: 1,
      }, 'llama.cpp Fallback'),
      block('service-deploy', 'service-deploy', 1840, 20, {
        target: 'Docker',
        port: 8000,
        replicas: 1,
      }),
      block('service-deploy-local', 'service-deploy', 1840, 220, {
        target: 'local process',
        port: 8080,
        replicas: 1,
      }, 'Local Fallback Deploy'),
      block('health-check', 'health-check', 2100, 110, {
        endpoint: 'http://127.0.0.1:8000/v1/models',
        timeoutSec: 120,
      }),
      block('inference-call', 'inference-call', 2360, 110, {
        prompt: '用中文解释 KV cache 如何减少重复计算。',
        temperature: 0.3,
        maxTokens: 512,
        stream: true,
      }),
      block('smoke-test', 'smoke-test', 2620, -60),
      block('api-compat-test', 'api-compat-test', 2620, 110),
      block('latency-benchmark', 'latency-benchmark', 2880, -60, {
        targetP95Ms: 300,
        concurrency: 6,
      }),
      block('quality-eval', 'quality-eval', 2880, 110, {
        suite: 'Chinese QA set',
        minimumScore: 0.82,
      }),
      block('optimize-loop', 'optimize-loop', 3140, 20, {
        loops: 4,
        strategy: 'critic-guided retry',
        retryBudget: 3,
      }),
      block('final-report', 'final-report', 3400, 110),
    ],
    edges: [
      edge('intent-parser', 'hardware-probe', 'normal', 'constraints'),
      edge('hardware-probe', 'model-selector', 'normal', 'capacity'),
      edge('model-selector', 'human-approval', 'human-approval', 'license gate'),
      edge('human-approval', 'model-download', 'normal', 'approved'),
      edge('model-selector', 'model-download', 'normal', 'candidate'),
      edge('model-download', 'model-validate', 'normal', 'files'),
      edge('model-download', 'model-selector', 'error', 'mirror fallback', 'download fails'),
      edge('model-validate', 'quantize-optimize', 'condition', 'low VRAM route', 'VRAM <= 16GB'),
      edge('hardware-probe', 'format-convert-gguf', 'condition', 'CPU fallback', 'VRAM <= 8GB or CUDA unavailable'),
      edge('format-convert-gguf', 'runtime-selector-llamacpp', 'normal', 'GGUF artifact'),
      edge('runtime-selector-llamacpp', 'service-deploy-local', 'normal', 'local server'),
      edge('quantize-optimize', 'runtime-selector', 'normal', 'optimized artifact'),
      edge('runtime-selector', 'service-deploy', 'normal', 'vLLM route'),
      edge('service-deploy', 'health-check', 'normal', 'endpoint'),
      edge('service-deploy-local', 'health-check', 'condition', 'fallback endpoint', 'vLLM cannot load'),
      edge('health-check', 'inference-call', 'normal', 'ready'),
      edge('inference-call', 'smoke-test', 'parallel', 'smoke'),
      edge('inference-call', 'api-compat-test', 'parallel', 'api'),
      edge('inference-call', 'latency-benchmark', 'parallel', 'latency'),
      edge('smoke-test', 'quality-eval', 'normal', 'responses'),
      edge('api-compat-test', 'quality-eval', 'normal', 'schema result'),
      edge('latency-benchmark', 'quality-eval', 'normal', 'latency scorecard'),
      edge('latency-benchmark', 'optimize-loop', 'retry', 'p95 miss', 'p95 > 300ms'),
      edge('quality-eval', 'optimize-loop', 'error', 'quality fail', 'score < 0.82'),
      edge('optimize-loop', 'runtime-selector', 'retry', 'apply diff'),
      edge('quality-eval', 'final-report', 'normal', 'accepted'),
      edge('optimize-loop', 'final-report', 'normal', 'best run'),
    ],
    loops: [
      loop({
        id: 'download-mirror-loop',
        type: 'retry',
        label: 'Download mirror retry',
        scope: 'multi-block',
        entryBlockId: 'model-selector',
        exitBlockId: 'model-download',
        includedBlockIds: ['model-selector', 'human-approval', 'model-download'],
        maxIterations: 2,
        exitCriteria: 'Model files are present with matching config and tokenizer assets.',
        failureCriteria: 'Both mirrors fail or checksum mismatch repeats twice.',
        agentEditableParams: ['source', 'mirrorFallback', 'cacheDir', 'resume'],
        frozenParams: ['model', 'licenseGate'],
        variationStrategy: 'Switch mirror order, resume partial files, and keep the selected model fixed.',
        rollbackPolicy: 'Return to Model Selector only when all download sources fail.',
        sourceEdgeIds: ['model-download-model-selector-error'],
      }),
      loop({
        id: 'latency-repair-loop',
        type: 'repair',
        label: 'Latency repair loop',
        scope: 'multi-block',
        entryBlockId: 'runtime-selector',
        exitBlockId: 'quality-eval',
        includedBlockIds: [
          'runtime-selector',
          'runtime-selector-llamacpp',
          'service-deploy',
          'service-deploy-local',
          'health-check',
          'inference-call',
          'smoke-test',
          'api-compat-test',
          'latency-benchmark',
          'quality-eval',
          'optimize-loop',
        ],
        maxIterations: 4,
        exitCriteria: 'p95 latency <= 300ms and quality score >= 0.82.',
        failureCriteria: 'Retry budget exhausted or the same OOM/load error repeats twice.',
        agentEditableParams: ['framework', 'kvCache', 'maxModelLength', 'concurrency', 'quantization'],
        frozenParams: ['model', 'licenseGate', 'apiTarget'],
        variationStrategy: 'Patch runtime parameters from benchmark/error traces, then retry from Runtime Selector.',
        rollbackPolicy: 'Keep the best passing run; fall back to llama.cpp route if vLLM cannot load.',
        sourceEdgeIds: ['latency-benchmark-optimize-loop-retry', 'quality-eval-optimize-loop-error', 'optimize-loop-runtime-selector-retry'],
      }),
    ],
  }
}

function vllmThroughputGraph(): WorkflowGraph {
  return {
    failureBlockId: 'throughput-benchmark',
    retryStrategy: 'Increase max batched tokens, enable prefix cache, tune scheduler delay, and compare p95 latency guardrail.',
    expectedOutcome: 'vLLM reaches the target throughput while preserving latency and API compatibility gates.',
    blocks: [
      block('intent-parser', 'intent-parser', 0, 90, { taskType: 'chat', apiTarget: 'OpenAI-compatible HTTP', qualityFloor: 0.84 }),
      block('hardware-probe', 'hardware-probe', 260, 90, { gpuProfile: '8 x H100 80GB', cuda: '12.4', diskGb: 1000 }),
      block('docs-retrieval', 'docs-retrieval', 520, 90, { query: 'vLLM installation CUDA PyTorch serving OpenAI API', maxResults: 4, maxBytes: 250000 }),
      block('model-selector', 'model-selector', 780, 90, { model: 'Qwen2.5-14B-Instruct', source: 'Hugging Face', licenseGate: true }),
      block('model-download', 'model-download', 1040, 90, { cacheDir: '/models/qwen2.5-14b', resume: true, mirrorFallback: 'Hugging Face -> ModelScope' }),
      block('model-validate', 'model-validate', 1300, 90),
      block('quantize-optimize', 'quantize-optimize', 1560, 90, { quantization: 'none', kvCache: 'PagedAttention', maxModelLength: 32768 }),
      block('runtime-selector', 'runtime-selector', 1820, 90, { framework: 'vLLM', servingMode: 'OpenAI-compatible HTTP', tensorParallel: 4 }),
      block('service-deploy', 'service-deploy', 2080, 90, { target: 'Kubernetes', port: 8000, replicas: 2 }),
      block('health-check', 'health-check', 2340, 90),
      block('inference-call', 'inference-call', 2600, 90, { prompt: 'Summarize an infra incident report.', temperature: 0.2, maxTokens: 768, stream: true }),
      block('latency-benchmark', 'latency-benchmark', 2860, -40, { targetP95Ms: 240, concurrency: 64 }),
      block('throughput-benchmark', 'throughput-benchmark', 2860, 130, { targetTps: 36000, durationSec: 180 }),
      block('api-compat-test', 'api-compat-test', 2860, 300),
      block('quality-eval', 'quality-eval', 3120, 90, { suite: 'MT-Bench + latency', minimumScore: 0.84 }),
      block('optimize-loop', 'optimize-loop', 3380, 90, { loops: 6, strategy: 'Bayesian sweep', retryBudget: 4 }),
      block('final-report', 'final-report', 3640, 90, { artifactStore: 'S3 / OSS', includeReplay: true }),
    ],
    edges: [
      edge('intent-parser', 'hardware-probe', 'normal', 'constraints'),
      edge('hardware-probe', 'docs-retrieval', 'normal', 'GPU capacity'),
      edge('docs-retrieval', 'model-selector', 'normal', 'current docs'),
      edge('model-selector', 'model-download', 'normal', 'candidate'),
      edge('model-download', 'model-validate', 'normal', 'files'),
      edge('model-validate', 'quantize-optimize', 'normal', 'validated'),
      edge('quantize-optimize', 'runtime-selector', 'normal', 'vLLM params'),
      edge('runtime-selector', 'service-deploy', 'normal', 'runtime plan'),
      edge('service-deploy', 'health-check', 'normal', 'endpoint'),
      edge('health-check', 'inference-call', 'normal', 'ready'),
      edge('inference-call', 'latency-benchmark', 'parallel', 'tail latency'),
      edge('inference-call', 'throughput-benchmark', 'parallel', 'tokens/s'),
      edge('inference-call', 'api-compat-test', 'parallel', 'schema'),
      edge('latency-benchmark', 'quality-eval', 'normal', 'latency guard'),
      edge('throughput-benchmark', 'quality-eval', 'normal', 'throughput guard'),
      edge('api-compat-test', 'quality-eval', 'normal', 'API guard'),
      edge('throughput-benchmark', 'optimize-loop', 'retry', 'TPS miss', 'tokens/s < 36000'),
      edge('latency-benchmark', 'optimize-loop', 'condition', 'latency guardrail', 'p95 > 240ms'),
      edge('optimize-loop', 'runtime-selector', 'retry', 'scheduler diff'),
      edge('quality-eval', 'final-report', 'normal', 'accepted'),
      edge('optimize-loop', 'final-report', 'normal', 'best candidate'),
    ],
    loops: [
      loop({
        id: 'throughput-optimization-loop',
        type: 'optimization',
        label: 'Throughput optimization loop',
        scope: 'multi-block',
        entryBlockId: 'runtime-selector',
        exitBlockId: 'quality-eval',
        includedBlockIds: [
          'runtime-selector',
          'service-deploy',
          'health-check',
          'inference-call',
          'latency-benchmark',
          'throughput-benchmark',
          'api-compat-test',
          'quality-eval',
          'optimize-loop',
        ],
        maxIterations: 6,
        exitCriteria: 'tokens/s >= 36000 while p95 latency and API compatibility stay within guardrails.',
        failureCriteria: 'Throughput target misses after Bayesian sweep budget is exhausted.',
        agentEditableParams: ['tensorParallel', 'replicas', 'concurrency', 'targetTps', 'kvCache', 'schedulerDelay'],
        frozenParams: ['model', 'source', 'qualityFloor'],
        variationStrategy: 'Compare scheduler/cache candidates, keep p95 guardrail, and retry from Runtime Selector.',
        rollbackPolicy: 'Promote the best candidate that satisfies latency and API gates.',
        sourceEdgeIds: ['throughput-benchmark-optimize-loop-retry', 'latency-benchmark-optimize-loop-condition', 'optimize-loop-runtime-selector-retry'],
      }),
    ],
  }
}

function qwen3AutonomousLocalGraph(): WorkflowGraph {
  return {
    failureBlockId: 'autonomous-local-deploy',
    retryStrategy: 'Retry the autonomous local deployment block with safer maxModelLen, mirror/source, or package choices while preserving the Qwen3-4B goal.',
    expectedOutcome: 'A locally served Qwen3-4B OpenAI-compatible endpoint, smoke inference response, benchmark metrics, and three optimization records.',
    blocks: [
      block('intent-parser', 'intent-parser', 0, 90, { taskType: 'chat', apiTarget: 'OpenAI-compatible HTTP', qualityFloor: 0.82 }),
      block('hardware-probe', 'hardware-probe', 260, 90, { gpuProfile: 'auto detect', cuda: 'auto detect', diskGb: 120 }),
      block('docs-retrieval', 'docs-retrieval', 520, 90, { query: 'vLLM 0.11.0 Qwen3-4B installation CUDA PyTorch dependencies OpenAI server', maxResults: 5, maxBytes: 500000 }),
      block('autonomous-local-deploy', 'autonomous-local-deploy', 800, 90, {
        modelId: 'Qwen/Qwen3-4B',
        modelSource: 'modelscope',
        localModelPath: '',
        envName: 'qwen3-4b-vllm-agent',
        isolateEnvPerRun: true,
        pythonVersion: '3.11',
        port: 8013,
        maxModelLen: 2048,
        runtimePackages: 'vllm==0.11.0,huggingface_hub>=0.24.0,modelscope>=1.18.0',
        prompt: 'Return a compact JSON health response for this local Qwen3 deployment.',
        dryRun: false,
        reuseExistingEnv: true,
        optimizationSteps: 3,
        benchmarkRequests: 3,
      }),
      block('optimize-loop', 'optimize-loop', 1080, 90, { loops: 3, strategy: 'retry safer local deployment settings', retryBudget: 3 }),
      block('final-report', 'final-report', 1340, 90, { artifactStore: 'local folder', includeReplay: true }),
    ],
    edges: [
      edge('intent-parser', 'hardware-probe', 'normal', 'constraints'),
      edge('hardware-probe', 'docs-retrieval', 'normal', 'local capacity'),
      edge('docs-retrieval', 'autonomous-local-deploy', 'normal', 'current install memory'),
      edge('autonomous-local-deploy', 'optimize-loop', 'normal', 'deployment benchmark summary'),
      edge('optimize-loop', 'autonomous-local-deploy', 'retry', 'retry local runbook', 'deployment, health, inference, or benchmark fails'),
      edge('optimize-loop', 'final-report', 'normal', 'accepted run'),
    ],
    loops: [
      loop({
        id: 'qwen3-local-deploy-retry-loop',
        type: 'repair',
        label: 'Qwen3 local deploy repair loop',
        scope: 'multi-block',
        entryBlockId: 'autonomous-local-deploy',
        exitBlockId: 'optimize-loop',
        includedBlockIds: ['autonomous-local-deploy', 'optimize-loop'],
        maxIterations: 3,
        exitCriteria: 'The local vLLM endpoint answers /v1/models, completes smoke inference, and records three optimization candidates.',
        failureCriteria: 'The deployment runtime still fails after retrying safer local settings.',
        agentEditableParams: ['modelSource', 'localModelPath', 'runtimePackages', 'maxModelLen', 'port', 'optimizationSteps', 'benchmarkRequests'],
        frozenParams: ['modelId', 'apiTarget'],
        variationStrategy: 'Use retrieval memory and failure traces to switch mirror/source, lower max model length, or reduce benchmark pressure.',
        rollbackPolicy: 'Keep the latest complete run artifact; otherwise emit the failed run logs for manual inspection.',
        sourceEdgeIds: ['optimize-loop-autonomous-local-deploy-retry'],
      }),
    ],
  }
}

function llamaCppFallbackGraph(): WorkflowGraph {
  return {
    failureBlockId: 'health-check',
    retryStrategy: 'Switch to llama.cpp server, lower context to 8k, use GGUF Q4_K_M, and retry with CPU/GPU split disabled.',
    expectedOutcome: 'A low-resource GGUF route produces a working local endpoint with transparent latency limitations.',
    blocks: [
      block('intent-parser', 'intent-parser', 0, 80, { taskType: 'chat', apiTarget: 'OpenAI-compatible HTTP', qualityFloor: 0.78 }),
      block('hardware-probe', 'hardware-probe', 260, 80, { gpuProfile: 'CPU only', cuda: 'not available', diskGb: 80 }),
      block('model-selector', 'model-selector', 520, 80, { model: 'Qwen2.5-7B-Instruct', source: 'ModelScope', licenseGate: true }),
      block('model-download', 'model-download', 790, 80, { cacheDir: '/models/gguf-source', resume: true, mirrorFallback: 'ModelScope -> Hugging Face' }),
      block('model-validate', 'model-validate', 1060, 80),
      block('format-convert-gguf', 'format-convert', 1320, 80, { targetFormat: 'GGUF', quantProfile: 'GGUF Q4_K_M' }, 'GGUF Convert'),
      block('runtime-selector', 'runtime-selector', 1580, 80, { framework: 'llama.cpp', servingMode: 'OpenAI-compatible HTTP', tensorParallel: 1 }),
      block('service-deploy', 'service-deploy', 1840, 80, { target: 'local process', port: 8080, replicas: 1 }),
      block('health-check', 'health-check', 2100, 80, { endpoint: 'http://127.0.0.1:8080/v1/models', timeoutSec: 180 }),
      block('inference-call', 'inference-call', 2360, 80, { prompt: '请用中文介绍本地模型部署的优缺点。', temperature: 0.4, maxTokens: 384, stream: true }),
      block('smoke-test', 'smoke-test', 2620, -40, { cases: 4, passRate: 1 }),
      block('latency-benchmark', 'latency-benchmark', 2620, 130, { targetP95Ms: 1600, concurrency: 1 }),
      block('quality-eval', 'quality-eval', 2880, 80, { suite: 'Chinese QA set', minimumScore: 0.78 }),
      block('optimize-loop', 'optimize-loop', 3140, 80, { loops: 3, strategy: 'grid fallback', retryBudget: 2 }),
      block('final-report', 'final-report', 3400, 80, { artifactStore: 'local folder', includeReplay: true }),
    ],
    edges: [
      edge('intent-parser', 'hardware-probe', 'normal', 'constraints'),
      edge('hardware-probe', 'model-selector', 'condition', 'CPU route', 'no CUDA or VRAM < 8GB'),
      edge('model-selector', 'model-download', 'normal', 'candidate'),
      edge('model-download', 'model-validate', 'normal', 'files'),
      edge('model-validate', 'format-convert-gguf', 'normal', 'HF checkpoint'),
      edge('format-convert-gguf', 'runtime-selector', 'normal', 'GGUF Q4_K_M'),
      edge('runtime-selector', 'service-deploy', 'normal', 'llama.cpp server'),
      edge('service-deploy', 'health-check', 'normal', 'endpoint'),
      edge('health-check', 'inference-call', 'normal', 'ready'),
      edge('health-check', 'optimize-loop', 'error', 'load failed', 'context or mmap setting fails'),
      edge('optimize-loop', 'service-deploy', 'retry', 'retry deploy'),
      edge('inference-call', 'smoke-test', 'parallel', 'smoke'),
      edge('inference-call', 'latency-benchmark', 'parallel', 'latency'),
      edge('smoke-test', 'quality-eval', 'normal', 'responses'),
      edge('latency-benchmark', 'quality-eval', 'normal', 'latency note'),
      edge('quality-eval', 'final-report', 'normal', 'accepted'),
      edge('optimize-loop', 'final-report', 'normal', 'fallback report'),
    ],
    loops: [
      loop({
        id: 'gguf-load-repair-loop',
        type: 'repair',
        label: 'GGUF load repair loop',
        scope: 'multi-block',
        entryBlockId: 'service-deploy',
        exitBlockId: 'health-check',
        includedBlockIds: ['service-deploy', 'health-check', 'inference-call', 'smoke-test', 'latency-benchmark', 'quality-eval', 'optimize-loop'],
        maxIterations: 3,
        exitCriteria: 'llama.cpp endpoint loads the model and answers the health check.',
        failureCriteria: 'Context/mmap/thread setting still fails after retry budget.',
        agentEditableParams: ['target', 'port', 'timeoutSec', 'contextLength', 'mmap', 'threads'],
        frozenParams: ['model', 'targetFormat', 'quantProfile'],
        variationStrategy: 'Lower context, disable fragile memory mapping, and retry local process deployment.',
        rollbackPolicy: 'Emit fallback report with explicit CPU latency limitation.',
        sourceEdgeIds: ['health-check-optimize-loop-error', 'optimize-loop-service-deploy-retry'],
      }),
    ],
  }
}

function tensorRtRollbackGraph(): WorkflowGraph {
  return {
    failureBlockId: 'quality-eval',
    retryStrategy: 'Rollback int4 engine to fp16 or SmoothQuant int8, keep scheduler changes, rebuild engine, and rerun quality gate.',
    expectedOutcome: 'TensorRT-LLM performance path is accepted only after quality regression rollback.',
    blocks: [
      block('intent-parser', 'intent-parser', 0, 90, { taskType: 'chat', apiTarget: 'gRPC streaming', qualityFloor: 0.86 }),
      block('hardware-probe', 'hardware-probe', 260, 90, { gpuProfile: '8 x H100 80GB', cuda: '12.4', diskGb: 1200 }),
      block('model-selector', 'model-selector', 520, 90, { model: 'Llama-3.1-8B-Instruct', source: 'Hugging Face', licenseGate: true }),
      block('human-approval', 'human-approval', 520, 270, { reason: 'production release', required: true }),
      block('model-download', 'model-download', 790, 90, { cacheDir: '/models/trt-source', resume: true, mirrorFallback: 'Hugging Face -> ModelScope' }),
      block('model-validate', 'model-validate', 1060, 90),
      block('format-convert-trt', 'format-convert', 1320, 90, { targetFormat: 'TensorRT-LLM engine', quantProfile: 'AWQ int4' }, 'TensorRT Engine Build'),
      block('quantize-optimize', 'quantize-optimize', 1580, 90, { quantization: 'AWQ int4', kvCache: 'static cache', maxModelLength: 32768 }),
      block('runtime-selector', 'runtime-selector', 1840, 90, { framework: 'TensorRT-LLM', servingMode: 'gRPC streaming', tensorParallel: 4 }),
      block('service-deploy', 'service-deploy', 2100, 90, { target: 'Kubernetes', port: 9000, replicas: 2 }),
      block('health-check', 'health-check', 2360, 90, { endpoint: 'grpc://trt-runtime:9000/health', timeoutSec: 240 }),
      block('inference-call', 'inference-call', 2620, 90, { prompt: 'Explain speculative decoding in one paragraph.', temperature: 0.2, maxTokens: 512, stream: true }),
      block('throughput-benchmark', 'throughput-benchmark', 2880, -40, { targetTps: 52000, durationSec: 180 }),
      block('quality-eval', 'quality-eval', 2880, 140, { suite: 'internal regression prompts', minimumScore: 0.86 }),
      block('rollback-policy', 'rollback-policy', 3140, 140, { policy: 'auto rollback', guardrail: 'quality regression' }),
      block('optimize-loop', 'optimize-loop', 3400, 90, { loops: 5, strategy: 'critic-guided retry', retryBudget: 3 }),
      block('final-report', 'final-report', 3660, 90, { artifactStore: 'internal registry', includeReplay: true }),
    ],
    edges: [
      edge('intent-parser', 'hardware-probe', 'normal', 'constraints'),
      edge('hardware-probe', 'model-selector', 'normal', 'H100 profile'),
      edge('model-selector', 'human-approval', 'human-approval', 'release gate'),
      edge('human-approval', 'model-download', 'normal', 'approved'),
      edge('model-selector', 'model-download', 'normal', 'candidate'),
      edge('model-download', 'model-validate', 'normal', 'files'),
      edge('model-validate', 'format-convert-trt', 'normal', 'validated'),
      edge('format-convert-trt', 'quantize-optimize', 'normal', 'engine candidate'),
      edge('quantize-optimize', 'runtime-selector', 'normal', 'engine params'),
      edge('runtime-selector', 'service-deploy', 'normal', 'runtime plan'),
      edge('service-deploy', 'health-check', 'normal', 'endpoint'),
      edge('health-check', 'inference-call', 'normal', 'ready'),
      edge('inference-call', 'throughput-benchmark', 'parallel', 'performance'),
      edge('inference-call', 'quality-eval', 'parallel', 'quality'),
      edge('throughput-benchmark', 'quality-eval', 'normal', 'perf context'),
      edge('quality-eval', 'rollback-policy', 'rollback', 'quality regression', 'score < 0.86'),
      edge('rollback-policy', 'format-convert-trt', 'rollback', 'rebuild fp16/int8'),
      edge('rollback-policy', 'optimize-loop', 'retry', 'retry with diff'),
      edge('optimize-loop', 'runtime-selector', 'retry', 'apply scheduler diff'),
      edge('quality-eval', 'final-report', 'normal', 'accepted'),
      edge('optimize-loop', 'final-report', 'normal', 'best engine'),
    ],
    loops: [
      loop({
        id: 'quality-rollback-loop',
        type: 'rollback',
        label: 'Quality rollback loop',
        scope: 'multi-block',
        entryBlockId: 'format-convert-trt',
        exitBlockId: 'quality-eval',
        includedBlockIds: [
          'format-convert-trt',
          'quantize-optimize',
          'runtime-selector',
          'service-deploy',
          'health-check',
          'inference-call',
          'throughput-benchmark',
          'quality-eval',
          'rollback-policy',
          'optimize-loop',
        ],
        maxIterations: 5,
        exitCriteria: 'Quality score >= 0.86 while TensorRT throughput improvement remains positive.',
        failureCriteria: 'Quality regression persists after fp16/int8 rebuild candidates.',
        agentEditableParams: ['quantProfile', 'quantization', 'kvCache', 'tensorParallel', 'replicas', 'guardrail'],
        frozenParams: ['model', 'apiTarget', 'productionApproval'],
        variationStrategy: 'Rollback unsafe int4 engine settings, rebuild candidate engines, and replay quality gate.',
        rollbackPolicy: 'Restore fp16 or SmoothQuant int8 engine before final report.',
        humanApprovalRequired: true,
        sourceEdgeIds: [
          'quality-eval-rollback-policy-rollback',
          'rollback-policy-format-convert-trt-rollback',
          'rollback-policy-optimize-loop-retry',
          'optimize-loop-runtime-selector-retry',
        ],
      }),
    ],
  }
}

function graphForCase(caseId: string): WorkflowGraph {
  if (caseId === 'qwen3-4b-autonomous-local') return qwen3AutonomousLocalGraph()
  if (caseId === 'vllm-throughput') return vllmThroughputGraph()
  if (caseId === 'llamacpp-gguf-fallback') return llamaCppFallbackGraph()
  if (caseId === 'tensorrt-rollback') return tensorRtRollbackGraph()
  return localLowVramGraph()
}

export function getWorkflowBlockDefinition(type: string) {
  return definitionFor(type)
}

export function getPlannerCaseById(id: string): PlannerCase {
  return plannerCases.find((plannerCase) => plannerCase.id === id) ?? plannerCases[0]
}

export function selectPlannerCase(prompt: string): PlannerCase {
  const normalized = prompt.toLowerCase()

  if (
    normalized.includes('qwen3') ||
    normalized.includes('qwen/qwen3') ||
    normalized.includes('qwen3-4b') ||
    normalized.includes('qwen 3') ||
    normalized.includes('from zero') ||
    normalized.includes('从零') ||
    normalized.includes('3 step') ||
    normalized.includes('3step') ||
    normalized.includes('三次') ||
    normalized.includes('三步')
  ) {
    return getPlannerCaseById('qwen3-4b-autonomous-local')
  }

  if (normalized.includes('tensorrt') || normalized.includes('trt') || normalized.includes('回滚')) {
    return getPlannerCaseById('tensorrt-rollback')
  }

  if (normalized.includes('gguf') || normalized.includes('llama.cpp') || normalized.includes('cpu') || normalized.includes('显存很小')) {
    return getPlannerCaseById('llamacpp-gguf-fallback')
  }

  if (normalized.includes('throughput') || normalized.includes('tokens/s') || normalized.includes('高吞吐') || normalized.includes('vllm')) {
    return getPlannerCaseById('vllm-throughput')
  }

  return getPlannerCaseById('local-7b-low-vram')
}

export function hydrateWorkflowBlock(spec: WorkflowBlockSpec, selected = false, status: StageStatus = 'idle', attempt = 0): WorkflowBlockData {
  const definition = definitionFor(spec.type)

  return {
    blockId: spec.id,
    blockType: spec.type,
    label: spec.label ?? definition.label,
    category: definition.category,
    description: spec.description ?? definition.description,
    adapter: spec.adapter ?? definition.adapter,
    inputs: definition.inputs,
    outputs: definition.outputs,
    params: {
      ...definition.defaultParams,
      ...spec.params,
    },
    status,
    attempt,
    selected,
    summary: definition.description,
  }
}

export function createBlockSpecFromDefinition(type: string, index: number, x = 120, y = 120): WorkflowBlockSpec {
  const definition = definitionFor(type)
  return {
    id: `${type}-${Date.now().toString(36)}-${index}`,
    type,
    label: definition.label,
    position: { x, y },
    params: definition.defaultParams,
  }
}

export function updateBlockParam(data: WorkflowBlockData, key: string, value: WorkflowParamValue): WorkflowBlockData {
  return {
    ...data,
    params: {
      ...data.params,
      [key]: value,
    },
  }
}

export function buildPlannerResult(prompt: string, forcedCaseId?: string): PlannerResult {
  const plannerCase = forcedCaseId ? getPlannerCaseById(forcedCaseId) : selectPlannerCase(prompt)
  const graph = graphForCase(plannerCase.id)

  return {
    id: plannerCase.id,
    title: plannerCase.title,
    prompt: prompt.trim() || plannerCase.prompt,
    graph,
    summary: [
      `Intent: ${plannerCase.intent}`,
      `Generated ${graph.blocks.length} blocks and ${graph.edges.length} semantic edges.`,
      `Primary retry target: ${graph.failureBlockId}.`,
    ],
    constraints: inferConstraints(plannerCase),
    recommendations: inferRecommendations(plannerCase),
    risks: [plannerCase.risk, graph.retryStrategy],
    branches: summarizeBranches(graph),
  }
}

function inferConstraints(plannerCase: PlannerCase) {
  if (plannerCase.id === 'qwen3-4b-autonomous-local') {
    return ['Qwen3-4B', 'from-zero local deployment', 'vLLM 0.11 runtime packages', 'OpenAI-compatible endpoint', 'three optimization steps']
  }

  if (plannerCase.id === 'vllm-throughput') {
    return ['OpenAI-compatible API', 'multi-GPU H100 profile', 'throughput target over tail latency', 'parallel benchmark gates']
  }

  if (plannerCase.id === 'llamacpp-gguf-fallback') {
    return ['CPU or very low VRAM', 'GGUF artifact required', 'local process deployment', 'latency is informative rather than blocking']
  }

  if (plannerCase.id === 'tensorrt-rollback') {
    return ['TensorRT-LLM engine build', 'production approval gate', 'quality floor >= 0.86', 'rollback on quantization regression']
  }

  return ['Chinese chat model', 'OpenAI-compatible HTTP', 'single local machine', 'VRAM-saving quantization path']
}

function inferRecommendations(plannerCase: PlannerCase) {
  if (plannerCase.id === 'qwen3-4b-autonomous-local') {
    return ['Retrieve current vLLM/Qwen install guidance first', 'Run the deployment through the autonomous local block runtime', 'Keep all logs and benchmark candidates as artifacts']
  }

  if (plannerCase.id === 'vllm-throughput') {
    return ['Use vLLM with tensor parallelism', 'Run latency and throughput benchmarks in parallel', 'Tune scheduler and cache settings inside retry loop']
  }

  if (plannerCase.id === 'llamacpp-gguf-fallback') {
    return ['Convert to GGUF Q4_K_M', 'Deploy llama.cpp server locally', 'Keep final report explicit about CPU latency tradeoffs']
  }

  if (plannerCase.id === 'tensorrt-rollback') {
    return ['Build TensorRT-LLM engine', 'Measure throughput before quality gate', 'Rollback int4 settings when regression appears']
  }

  return ['Start with Qwen2.5-7B-Instruct', 'Use AWQ int4 plus bounded context', 'Keep llama.cpp GGUF fallback branch attached']
}

function summarizeBranches(graph: WorkflowGraph) {
  const byKind = graph.edges.reduce(
    (acc, item) => {
      acc[item.kind] = (acc[item.kind] ?? 0) + 1
      return acc
    },
    {} as Record<WorkflowEdgeKind, number>,
  )

  return Object.entries(byKind).map(([kind, count]) => `${kind}: ${count}`)
}
