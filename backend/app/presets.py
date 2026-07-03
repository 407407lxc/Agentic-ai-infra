from __future__ import annotations

from collections import Counter
import os
import re

from .models import (
    EdgeDataContract,
    PlannerResult,
    WorkflowBlockDefinition,
    WorkflowBlockSpec,
    WorkflowEdgeKind,
    WorkflowEdgeSpec,
    WorkflowGraph,
    WorkflowLoopPolicy,
)


PLANNER_CASES = {
    "local-7b-low-vram": {
        "title": "Local Chinese 7B",
        "prompt": "Deploy a local Chinese 7B chat model with an OpenAI-compatible API and low VRAM usage.",
        "intent": "Local chat model deployment with OpenAI-compatible HTTP and memory-aware optimization.",
        "risk": "Low VRAM can force quantization, shorter context, or a llama.cpp fallback.",
    },
    "vllm-throughput": {
        "title": "High-throughput vLLM",
        "prompt": "Deploy a high-throughput vLLM service with an OpenAI-compatible API and maximize tokens/s.",
        "intent": "Production-style vLLM deployment with throughput-oriented runtime settings and benchmark branches.",
        "risk": "Aggressive batching can improve throughput while hurting p95 latency.",
    },
    "qwen3-4b-autonomous-local": {
        "title": "Qwen3-4B Autonomous Local",
        "prompt": "From zero, deploy Qwen3-4B locally with vLLM, run inference, benchmark, and perform three optimization steps.",
        "intent": "Goal-prompt-driven local Qwen3-4B deployment where the global graph schedules a block-local autonomous deployment runtime.",
        "risk": "Model download, CUDA/vLLM compatibility, GPU memory, or network access can fail and require bounded retries.",
    },
    "qwen2.5-0.5b-autonomous-local": {
        "title": "Qwen2.5-0.5B Autonomous Local",
        "prompt": "From zero, deploy Qwen2.5-0.5B-Instruct locally with vLLM, run inference, benchmark, and perform three optimization steps.",
        "intent": "Goal-prompt-driven lightweight Qwen2.5-0.5B-Instruct deployment where the global graph schedules a block-local autonomous deployment runtime.",
        "risk": "vLLM/CUDA compatibility, package resolution, network access, or model download can fail and require bounded retries.",
    },
    "llamacpp-gguf-fallback": {
        "title": "GGUF Fallback",
        "prompt": "Run a Chinese chat model on CPU or very low VRAM using GGUF and llama.cpp.",
        "intent": "Low-resource local deployment using GGUF conversion and llama.cpp server fallback.",
        "risk": "CPU-only deployments may pass correctness but miss interactive latency targets.",
    },
    "tensorrt-rollback": {
        "title": "TensorRT Rollback",
        "prompt": "Use TensorRT-LLM for high performance, but rollback if quantization hurts quality.",
        "intent": "TensorRT-LLM engine build with quantization regression checks and rollback policy.",
        "risk": "Engine build and quantization can pass performance tests while failing quality regression.",
    },
    "terminal-bench-harbor": {
        "title": "Terminal-Bench Harbor Task",
        "prompt": "Solve a Terminal-Bench task inside a Harbor sandbox.",
        "intent": "Run a Terminal-Bench instruction through the formal workflow graph while block-local runtime owns sandbox command execution.",
        "risk": "Wrong sandbox command choices can fail verifier tests; retries must remain scoped to the block-local solve harness.",
    },
}


def _definition(
    type_: str,
    label: str,
    category: str,
    description: str,
    adapter: str,
    inputs: list[str],
    outputs: list[str],
    defaults: dict,
) -> WorkflowBlockDefinition:
    return WorkflowBlockDefinition(
        type=type_,
        label=label,
        category=category,
        description=description,
        adapter=adapter,
        inputs=inputs,
        outputs=outputs,
        defaultParams=defaults,
    )


WORKFLOW_BLOCK_DEFINITIONS: dict[str, WorkflowBlockDefinition] = {
    item.type: item
    for item in [
        _definition("intent-parser", "Requirement Parser", "intent", "Parse goal into constraints, SLOs, API target, and risk gates.", "internal", ["user prompt"], ["intent manifest", "constraint set"], {"taskType": "chat", "apiTarget": "OpenAI-compatible HTTP", "qualityFloor": 0.82}),
        _definition("hardware-probe", "Hardware Probe", "environment", "Inspect OS, CUDA, GPU memory, disk, and network access.", "shell", ["constraint set"], ["hardware report", "capacity estimate"], {"gpuProfile": "1 x RTX 4090 24GB", "cuda": "12.1", "diskGb": 200}),
        _definition("docs-retrieval", "Docs Retrieval", "retrieval", "Search current online documentation and preserve key setup instructions as workflow memory.", "web", ["constraint set", "hardware report"], ["retrieval memory", "source list", "key instructions"], {"query": "vLLM installation CUDA PyTorch serving OpenAI API", "maxResults": 4, "maxBytes": 250000}),
        _definition("model-selector", "Model Selector", "model", "Choose a model from task, license, source, and hardware constraints.", "rest", ["intent manifest", "hardware report"], ["model candidate", "license decision"], {"model": "Qwen2.5-7B-Instruct", "source": "ModelScope", "licenseGate": True}),
        _definition("model-download", "Model Download", "download", "Download config, tokenizer, and model weights with resumable retries.", "python", ["model candidate"], ["local model files"], {"cacheDir": "/models/cache", "resume": True, "mirrorFallback": "ModelScope -> Hugging Face"}),
        _definition("model-validate", "Model Validate", "validation", "Verify hashes, tokenizer, config shape, and architecture support.", "python", ["local model files"], ["validated checkpoint"], {"hashCheck": True, "tokenizerCheck": True, "runtimeSupport": True}),
        _definition("format-convert", "Format Convert", "conversion", "Convert checkpoints to GGUF, TensorRT-LLM engines, ONNX, or merged adapters.", "python", ["validated checkpoint"], ["runtime artifact"], {"targetFormat": "HF safetensors", "quantProfile": "none"}),
        _definition("quantize-optimize", "Quantize & Optimize", "optimization", "Apply memory and latency optimizations.", "python", ["validated checkpoint", "capacity estimate"], ["optimized model artifact", "optimization diff"], {"quantization": "AWQ int4", "kvCache": "PagedAttention", "maxModelLength": 32768}),
        _definition("runtime-selector", "Runtime Selector", "runtime", "Select inference framework and serving mode.", "internal", ["optimized model artifact", "constraint set"], ["runtime plan"], {"framework": "vLLM", "servingMode": "OpenAI-compatible HTTP", "tensorParallel": 1}),
        _definition("service-deploy", "Service Deploy", "deploy", "Deploy runtime as local process, container, Kubernetes service, or KServe endpoint.", "kubernetes", ["runtime plan"], ["serving endpoint"], {"target": "Docker", "port": 8000, "replicas": 1}),
        _definition("autonomous-local-deploy", "Autonomous Local Deploy", "deploy", "Run a block-local agent runtime that creates a conda env, installs vLLM, downloads the model, launches a local endpoint, verifies inference, benchmarks, and optimizes.", "python", ["retrieval memory", "hardware report", "model candidate"], ["serving endpoint", "deployment run log", "optimization report"], {"modelId": "Qwen/Qwen3-4B", "modelSource": "modelscope", "localModelPath": "", "envName": "qwen3-4b-vllm-agent", "isolateEnvPerRun": True, "pythonVersion": "3.11", "port": 8013, "maxModelLen": 2048, "runtimePackages": "vllm==0.11.0,huggingface_hub>=0.24.0,modelscope>=1.18.0", "prompt": "Return a compact JSON health response for this local Qwen3 deployment.", "reuseExistingEnv": True, "optimizationSteps": 3, "benchmarkRequests": 3}),
        _definition("health-check", "Health Check", "validation", "Check readiness, model load, endpoint reachability, and OpenAI schema.", "rest", ["serving endpoint"], ["healthy endpoint"], {"endpoint": "http://127.0.0.1:8000/v1/models", "timeoutSec": 120}),
        _definition("inference-call", "Inference Call", "inference", "Run a representative inference request.", "rest", ["healthy endpoint", "test prompt set"], ["model response", "token usage"], {"prompt": "Explain KV cache briefly.", "temperature": 0.3, "maxTokens": 512, "stream": True}),
        _definition("smoke-test", "Smoke Test", "test", "Run minimum viable prompts.", "rest", ["model response"], ["smoke result"], {"cases": 6, "passRate": 1}),
        _definition("api-compat-test", "API Compatibility Test", "test", "Verify OpenAI-compatible routes and streaming schema.", "rest", ["healthy endpoint"], ["compatibility report"], {"schema": "OpenAI chat completions", "streaming": True}),
        _definition("latency-benchmark", "Latency Benchmark", "test", "Measure p50, p95, and tail latency.", "python", ["healthy endpoint"], ["latency scorecard"], {"targetP95Ms": 250, "concurrency": 8}),
        _definition("throughput-benchmark", "Throughput Benchmark", "test", "Measure tokens/s, requests/s, and batching efficiency.", "python", ["healthy endpoint"], ["throughput scorecard"], {"targetTps": 2400, "durationSec": 120}),
        _definition("quality-eval", "Quality Eval", "evaluation", "Run prompt regression, task quality, safety, and quantization checks.", "python", ["model response", "scorecards"], ["quality gate"], {"suite": "Chinese QA set", "minimumScore": 0.82}),
        _definition("optimize-loop", "Optimize Loop", "control", "Patch parameters, retry stages, compare candidates, or rollback.", "internal", ["error trace", "scorecards"], ["config diff", "next trial plan"], {"loops": 4, "strategy": "critic-guided retry", "retryBudget": 3}),
        _definition("rollback-policy", "Rollback Policy", "control", "Rollback runtime, quantization, engine, prompt, or deployment on regression.", "internal", ["quality gate", "config diff"], ["rollback decision"], {"policy": "auto rollback", "guardrail": "quality regression"}),
        _definition("human-approval", "Human Approval", "control", "Pause for license, cost, destructive action, external API, or production approval.", "internal", ["risk decision"], ["approval decision"], {"reason": "license risk", "required": True}),
        _definition("tbench-task-intake", "T-Bench Task Intake", "intent", "Normalize a Terminal-Bench instruction into a typed task manifest.", "internal", ["terminal-bench instruction"], ["task manifest"], {"source": "harbor", "benchmark": "terminal-bench"}),
        _definition("tbench-sandbox-probe", "T-Bench Sandbox Probe", "environment", "Inspect the Harbor sandbox workspace without touching the host.", "shell", ["task manifest"], ["sandbox report"], {"maxDepth": 3, "maxFiles": 200}),
        _definition("tbench-agent-solve", "T-Bench Agent Solve", "execution", "Run the block-local planner, worker, verifier, and repair loop against a Harbor sandbox.", "shell", ["task manifest", "sandbox report"], ["command transcript", "candidate solution", "verification result"], {"maxCommands": 8, "commandTimeoutSec": 120, "verifyCommand": ""}),
        _definition("final-report", "Final Report", "artifact", "Emit deployment plan, metrics, artifacts, config diffs, and replay bundle.", "rest", ["best candidate", "scorecards", "approval decision"], ["run report", "artifact manifest"], {"artifactStore": "local folder", "includeReplay": True}),
    ]
}


def block(id_: str, type_: str, x: int, y: int, params: dict | None = None, label: str | None = None) -> WorkflowBlockSpec:
    return WorkflowBlockSpec(id=id_, type=type_, label=label, position={"x": x, "y": y}, params=params or {})


def edge(source: str, target: str, kind: WorkflowEdgeKind = "normal", label: str | None = None, condition: str | None = None) -> WorkflowEdgeSpec:
    return WorkflowEdgeSpec(id=f"{source}-{target}-{kind}", source=source, target=target, kind=kind, label=label or kind, condition=condition)


def _loop(**kwargs) -> WorkflowLoopPolicy:
    return WorkflowLoopPolicy(**kwargs)


def _local_graph() -> WorkflowGraph:
    blocks = [
        block("intent-parser", "intent-parser", 0, 80, {"taskType": "chat", "apiTarget": "OpenAI-compatible HTTP", "qualityFloor": 0.82}),
        block("hardware-probe", "hardware-probe", 260, 80, {"gpuProfile": "1 x RTX 3060 12GB", "cuda": "12.1", "diskGb": 160}),
        block("model-selector", "model-selector", 520, 20, {"model": "Qwen2.5-7B-Instruct", "source": "ModelScope", "licenseGate": True}),
        block("human-approval", "human-approval", 520, 210, {"reason": "license risk", "required": True}),
        block("model-download", "model-download", 790, 20, {"cacheDir": "/models/qwen2.5-7b", "resume": True, "mirrorFallback": "ModelScope -> Hugging Face"}),
        block("model-validate", "model-validate", 1060, 20),
        block("quantize-optimize", "quantize-optimize", 1320, 20, {"quantization": "AWQ int4", "kvCache": "PagedAttention", "maxModelLength": 16384}),
        block("format-convert-gguf", "format-convert", 1320, 220, {"targetFormat": "GGUF", "quantProfile": "GGUF Q4_K_M"}, "GGUF Fallback Convert"),
        block("runtime-selector", "runtime-selector", 1580, 20, {"framework": "vLLM", "servingMode": "OpenAI-compatible HTTP", "tensorParallel": 1}),
        block("runtime-selector-llamacpp", "runtime-selector", 1580, 220, {"framework": "llama.cpp", "servingMode": "OpenAI-compatible HTTP", "tensorParallel": 1}, "llama.cpp Fallback"),
        block("service-deploy", "service-deploy", 1840, 20, {"target": "Docker", "port": 8000, "replicas": 1}),
        block("service-deploy-local", "service-deploy", 1840, 220, {"target": "local process", "port": 8080, "replicas": 1}, "Local Fallback Deploy"),
        block("health-check", "health-check", 2100, 110, {"endpoint": "http://127.0.0.1:8000/v1/models", "timeoutSec": 120}),
        block("inference-call", "inference-call", 2360, 110),
        block("smoke-test", "smoke-test", 2620, -60),
        block("api-compat-test", "api-compat-test", 2620, 110),
        block("latency-benchmark", "latency-benchmark", 2880, -60, {"targetP95Ms": 300, "concurrency": 6}),
        block("quality-eval", "quality-eval", 2880, 110, {"suite": "Chinese QA set", "minimumScore": 0.82}),
        block("optimize-loop", "optimize-loop", 3140, 20, {"loops": 4, "strategy": "critic-guided retry", "retryBudget": 3}),
        block("final-report", "final-report", 3400, 110),
    ]
    edges = [
        edge("intent-parser", "hardware-probe", "normal", "constraints"),
        edge("hardware-probe", "model-selector", "normal", "capacity"),
        edge("model-selector", "human-approval", "human-approval", "license gate"),
        edge("human-approval", "model-download", "normal", "approved"),
        edge("model-selector", "model-download", "normal", "candidate"),
        edge("model-download", "model-validate", "normal", "files"),
        edge("model-download", "model-selector", "error", "mirror fallback", "download fails"),
        edge("model-validate", "quantize-optimize", "condition", "low VRAM route", "VRAM <= 16GB"),
        edge("hardware-probe", "format-convert-gguf", "condition", "CPU fallback", "VRAM <= 8GB or CUDA unavailable"),
        edge("format-convert-gguf", "runtime-selector-llamacpp", "normal", "GGUF artifact"),
        edge("runtime-selector-llamacpp", "service-deploy-local", "normal", "local server"),
        edge("quantize-optimize", "runtime-selector", "normal", "optimized artifact"),
        edge("runtime-selector", "service-deploy", "normal", "vLLM route"),
        edge("service-deploy", "health-check", "normal", "endpoint"),
        edge("service-deploy-local", "health-check", "condition", "fallback endpoint", "vLLM cannot load"),
        edge("health-check", "inference-call", "normal", "ready"),
        edge("inference-call", "smoke-test", "parallel", "smoke"),
        edge("inference-call", "api-compat-test", "parallel", "api"),
        edge("inference-call", "latency-benchmark", "parallel", "latency"),
        edge("smoke-test", "quality-eval", "normal", "responses"),
        edge("api-compat-test", "quality-eval", "normal", "schema result"),
        edge("latency-benchmark", "quality-eval", "normal", "latency scorecard"),
        edge("latency-benchmark", "optimize-loop", "retry", "p95 miss", "p95 > 300ms"),
        edge("quality-eval", "optimize-loop", "error", "quality fail", "score < 0.82"),
        edge("optimize-loop", "runtime-selector", "retry", "apply diff"),
        edge("quality-eval", "final-report", "normal", "accepted"),
        edge("optimize-loop", "final-report", "normal", "best run"),
    ]
    loops = [
        _loop(id="download-mirror-loop", type="retry", label="Download mirror retry", scope="multi-block", entryBlockId="model-selector", exitBlockId="model-download", includedBlockIds=["model-selector", "human-approval", "model-download"], maxIterations=2, exitCriteria="Model files are present with matching config and tokenizer assets.", failureCriteria="Both mirrors fail or checksum mismatch repeats twice.", agentEditableParams=["source", "mirrorFallback", "cacheDir", "resume"], frozenParams=["model", "licenseGate"], variationStrategy="Switch mirror order and resume partial files while keeping selected model fixed.", rollbackPolicy="Return to Model Selector only when all download sources fail.", sourceEdgeIds=["model-download-model-selector-error"]),
        _loop(id="latency-repair-loop", type="repair", label="Latency repair loop", scope="multi-block", entryBlockId="runtime-selector", exitBlockId="quality-eval", includedBlockIds=["runtime-selector", "runtime-selector-llamacpp", "service-deploy", "service-deploy-local", "health-check", "inference-call", "smoke-test", "api-compat-test", "latency-benchmark", "quality-eval", "optimize-loop"], maxIterations=4, exitCriteria="p95 latency <= 300ms and quality score >= 0.82.", failureCriteria="Retry budget exhausted or the same load error repeats twice.", agentEditableParams=["framework", "kvCache", "maxModelLength", "concurrency", "quantization"], frozenParams=["model", "licenseGate", "apiTarget"], variationStrategy="Patch runtime parameters from benchmark/error traces, then retry from Runtime Selector.", rollbackPolicy="Keep the best passing run; fall back to llama.cpp route if vLLM cannot load.", sourceEdgeIds=["latency-benchmark-optimize-loop-retry", "quality-eval-optimize-loop-error", "optimize-loop-runtime-selector-retry"]),
    ]
    return WorkflowGraph(blocks=blocks, edges=edges, loops=loops, failureBlockId="latency-benchmark", retryStrategy="Lower max model length, enable prefix cache, reduce batched tokens, and keep GGUF fallback warm.", expectedOutcome="Local Qwen 7B endpoint passes compatibility with int4 memory recovery and p95 latency repair.")


def _vllm_graph() -> WorkflowGraph:
    blocks = [
        block("intent-parser", "intent-parser", 0, 90),
        block("hardware-probe", "hardware-probe", 260, 90, {"gpuProfile": "8 x H100 80GB", "cuda": "12.4", "diskGb": 1000}),
        block("docs-retrieval", "docs-retrieval", 520, 90, {"query": "vLLM installation CUDA PyTorch serving OpenAI API", "maxResults": 4, "maxBytes": 250000}),
        block("model-selector", "model-selector", 780, 90, {"model": "Qwen2.5-14B-Instruct", "source": "Hugging Face", "licenseGate": True}),
        block("model-download", "model-download", 1040, 90),
        block("model-validate", "model-validate", 1300, 90),
        block("quantize-optimize", "quantize-optimize", 1560, 90, {"quantization": "none", "kvCache": "PagedAttention", "maxModelLength": 32768}),
        block("runtime-selector", "runtime-selector", 1820, 90, {"framework": "vLLM", "servingMode": "OpenAI-compatible HTTP", "tensorParallel": 4}),
        block("service-deploy", "service-deploy", 2080, 90, {"target": "Kubernetes", "port": 8000, "replicas": 2}),
        block("health-check", "health-check", 2340, 90),
        block("inference-call", "inference-call", 2600, 90),
        block("latency-benchmark", "latency-benchmark", 2860, -40, {"targetP95Ms": 240, "concurrency": 64}),
        block("throughput-benchmark", "throughput-benchmark", 2860, 130, {"targetTps": 36000, "durationSec": 180}),
        block("api-compat-test", "api-compat-test", 2860, 300),
        block("quality-eval", "quality-eval", 3120, 90, {"suite": "MT-Bench + latency", "minimumScore": 0.84}),
        block("optimize-loop", "optimize-loop", 3380, 90, {"loops": 6, "strategy": "Bayesian sweep", "retryBudget": 4}),
        block("final-report", "final-report", 3640, 90),
    ]
    edges = [edge(blocks[i].id, blocks[i + 1].id, "normal", "next") for i in range(10)]
    edges += [
        edge("inference-call", "latency-benchmark", "parallel", "tail latency"),
        edge("inference-call", "throughput-benchmark", "parallel", "tokens/s"),
        edge("inference-call", "api-compat-test", "parallel", "schema"),
        edge("latency-benchmark", "quality-eval", "normal", "latency guard"),
        edge("throughput-benchmark", "quality-eval", "normal", "throughput guard"),
        edge("api-compat-test", "quality-eval", "normal", "API guard"),
        edge("throughput-benchmark", "optimize-loop", "retry", "TPS miss", "tokens/s < 36000"),
        edge("latency-benchmark", "optimize-loop", "condition", "latency guardrail", "p95 > 240ms"),
        edge("optimize-loop", "runtime-selector", "retry", "scheduler diff"),
        edge("quality-eval", "final-report", "normal", "accepted"),
        edge("optimize-loop", "final-report", "normal", "best candidate"),
    ]
    loops = [
        _loop(id="throughput-optimization-loop", type="optimization", label="Throughput optimization loop", scope="multi-block", entryBlockId="runtime-selector", exitBlockId="quality-eval", includedBlockIds=["runtime-selector", "service-deploy", "health-check", "inference-call", "latency-benchmark", "throughput-benchmark", "api-compat-test", "quality-eval", "optimize-loop"], maxIterations=6, exitCriteria="tokens/s >= 36000 while p95 latency and API compatibility stay within guardrails.", failureCriteria="Throughput target misses after sweep budget is exhausted.", agentEditableParams=["tensorParallel", "replicas", "concurrency", "targetTps", "kvCache", "schedulerDelay"], frozenParams=["model", "source", "qualityFloor"], variationStrategy="Compare scheduler/cache candidates, keep p95 guardrail, and retry from Runtime Selector.", rollbackPolicy="Promote the best candidate that satisfies latency and API gates.", sourceEdgeIds=["throughput-benchmark-optimize-loop-retry", "latency-benchmark-optimize-loop-condition", "optimize-loop-runtime-selector-retry"])
    ]
    return WorkflowGraph(blocks=blocks, edges=edges, loops=loops, failureBlockId="throughput-benchmark", retryStrategy="Increase max batched tokens, enable prefix cache, tune scheduler delay, and compare p95 latency guardrail.", expectedOutcome="vLLM reaches target throughput while preserving latency and API compatibility gates.")


def _qwen3_autonomous_graph() -> WorkflowGraph:
    blocks = [
        block("intent-parser", "intent-parser", 0, 90, {"taskType": "chat", "apiTarget": "OpenAI-compatible HTTP", "qualityFloor": 0.82}),
        block("hardware-probe", "hardware-probe", 260, 90, {"gpuProfile": "auto detect", "cuda": "auto detect", "diskGb": 120}),
        block("docs-retrieval", "docs-retrieval", 520, 90, {"query": "vLLM 0.11.0 Qwen3-4B installation CUDA PyTorch dependencies OpenAI server", "maxResults": 5, "maxBytes": 500000}),
        block(
            "autonomous-local-deploy",
            "autonomous-local-deploy",
            800,
            90,
            {
                "modelId": "Qwen/Qwen3-4B",
                "modelSource": "modelscope",
                "localModelPath": "",
                "envName": "qwen3-4b-vllm-agent",
                "isolateEnvPerRun": True,
                "pythonVersion": "3.11",
                "port": 8013,
                "maxModelLen": 2048,
                "runtimePackages": "vllm==0.11.0,huggingface_hub>=0.24.0,modelscope>=1.18.0",
                "prompt": "Return a compact JSON health response for this local Qwen3 deployment.",
                "reuseExistingEnv": True,
                "optimizationSteps": 3,
                "benchmarkRequests": 3,
            },
        ),
        block("optimize-loop", "optimize-loop", 1080, 90, {"loops": 3, "strategy": "retry safer local deployment settings", "retryBudget": 3}),
        block("final-report", "final-report", 1340, 90, {"artifactStore": "local folder", "includeReplay": True}),
    ]
    edges = [
        edge("intent-parser", "hardware-probe", "normal", "constraints"),
        edge("hardware-probe", "docs-retrieval", "normal", "local capacity"),
        edge("docs-retrieval", "autonomous-local-deploy", "normal", "current install memory"),
        edge("autonomous-local-deploy", "optimize-loop", "normal", "deployment benchmark summary"),
        edge("optimize-loop", "autonomous-local-deploy", "retry", "retry local runbook", "deployment, health, inference, or benchmark fails"),
        edge("optimize-loop", "final-report", "normal", "accepted run"),
    ]
    loops = [
        _loop(
            id="qwen3-local-deploy-retry-loop",
            type="repair",
            label="Qwen3 local deploy repair loop",
            scope="multi-block",
            entryBlockId="autonomous-local-deploy",
            exitBlockId="optimize-loop",
            includedBlockIds=["autonomous-local-deploy", "optimize-loop"],
            maxIterations=3,
            exitCriteria="The local vLLM endpoint answers /v1/models, completes smoke inference, and records three optimization candidates.",
            failureCriteria="The deployment runtime still fails after retrying safer local settings.",
            agentEditableParams=["modelSource", "localModelPath", "runtimePackages", "maxModelLen", "gpuMemoryUtilization", "port", "optimizationSteps", "benchmarkRequests"],
            frozenParams=["modelId", "apiTarget"],
            variationStrategy="Use retrieval memory and failure traces to switch mirror/source, lower max model length, or reduce benchmark pressure.",
            rollbackPolicy="Keep the latest complete run artifact; otherwise emit the failed run logs for manual inspection.",
            sourceEdgeIds=["optimize-loop-autonomous-local-deploy-retry"],
        )
    ]
    return WorkflowGraph(
        blocks=blocks,
        edges=edges,
        loops=loops,
        failureBlockId="autonomous-local-deploy",
        retryStrategy="Retry the autonomous local deployment block with safer maxModelLen, mirror/source, or package choices while preserving the Qwen3-4B goal.",
        expectedOutcome="A locally served Qwen3-4B OpenAI-compatible endpoint, smoke inference response, benchmark metrics, and three optimization records.",
    )


def _qwen25_autonomous_graph() -> WorkflowGraph:
    graph = _qwen3_autonomous_graph()
    for block_item in graph.blocks:
        if block_item.id == "docs-retrieval":
            block_item.params = {
                **(block_item.params or {}),
                "query": "vLLM 0.11.0 Qwen2.5-0.5B-Instruct installation CUDA PyTorch dependencies OpenAI server",
            }
        if block_item.id == "autonomous-local-deploy":
            block_item.params = {
                **(block_item.params or {}),
                "modelId": "Qwen/Qwen2.5-0.5B-Instruct",
                "modelSource": "modelscope",
                "localModelPath": "",
                "envName": "qwen25-05b-vllm-agent",
                "port": 8014,
                "maxModelLen": 2048,
                "gpuMemoryUtilization": 0.75,
                "runtimePackages": "vllm==0.11.0,transformers<5,huggingface_hub>=0.24.0,modelscope>=1.18.0",
                "prompt": "Return a compact JSON health response for this local Qwen2.5 deployment.",
                "optimizationSteps": 3,
                "benchmarkRequests": 3,
            }
    for loop_item in graph.loops:
        if loop_item.id == "qwen3-local-deploy-retry-loop":
            loop_item.id = "qwen25-local-deploy-retry-loop"
            loop_item.label = "Qwen2.5 local deploy repair loop"
            loop_item.exitCriteria = "The local vLLM endpoint answers /v1/models, completes smoke inference for Qwen2.5-0.5B-Instruct, and records three optimization candidates."
            loop_item.failureCriteria = "The lightweight deployment runtime still fails after retrying safer local settings."
    graph.retryStrategy = "Retry the autonomous local deployment block with safer maxModelLen, mirror/source, or package choices while preserving the Qwen2.5-0.5B-Instruct goal."
    graph.expectedOutcome = "A locally served Qwen2.5-0.5B-Instruct OpenAI-compatible endpoint, smoke inference response, benchmark metrics, and three optimization records."
    return graph


def _gguf_graph() -> WorkflowGraph:
    blocks = [
        block("intent-parser", "intent-parser", 0, 80),
        block("hardware-probe", "hardware-probe", 260, 80, {"gpuProfile": "CPU only", "cuda": "not available", "diskGb": 80}),
        block("model-selector", "model-selector", 520, 80),
        block("model-download", "model-download", 790, 80),
        block("model-validate", "model-validate", 1060, 80),
        block("format-convert-gguf", "format-convert", 1320, 80, {"targetFormat": "GGUF", "quantProfile": "GGUF Q4_K_M"}, "GGUF Convert"),
        block("runtime-selector", "runtime-selector", 1580, 80, {"framework": "llama.cpp", "servingMode": "OpenAI-compatible HTTP", "tensorParallel": 1}),
        block("service-deploy", "service-deploy", 1840, 80, {"target": "local process", "port": 8080, "replicas": 1}),
        block("health-check", "health-check", 2100, 80, {"endpoint": "http://127.0.0.1:8080/v1/models", "timeoutSec": 180}),
        block("inference-call", "inference-call", 2360, 80),
        block("smoke-test", "smoke-test", 2620, -40),
        block("latency-benchmark", "latency-benchmark", 2620, 130, {"targetP95Ms": 1600, "concurrency": 1}),
        block("quality-eval", "quality-eval", 2880, 80, {"suite": "Chinese QA set", "minimumScore": 0.78}),
        block("optimize-loop", "optimize-loop", 3140, 80, {"loops": 3, "strategy": "grid fallback", "retryBudget": 2}),
        block("final-report", "final-report", 3400, 80),
    ]
    edges = [edge(blocks[i].id, blocks[i + 1].id, "normal", "next") for i in range(10)]
    edges += [
        edge("health-check", "optimize-loop", "error", "load failed", "context or mmap setting fails"),
        edge("optimize-loop", "service-deploy", "retry", "retry deploy"),
        edge("inference-call", "smoke-test", "parallel", "smoke"),
        edge("inference-call", "latency-benchmark", "parallel", "latency"),
        edge("smoke-test", "quality-eval", "normal", "responses"),
        edge("latency-benchmark", "quality-eval", "normal", "latency note"),
        edge("quality-eval", "final-report", "normal", "accepted"),
        edge("optimize-loop", "final-report", "normal", "fallback report"),
    ]
    loops = [
        _loop(id="gguf-load-repair-loop", type="repair", label="GGUF load repair loop", scope="multi-block", entryBlockId="service-deploy", exitBlockId="health-check", includedBlockIds=["service-deploy", "health-check", "inference-call", "smoke-test", "latency-benchmark", "quality-eval", "optimize-loop"], maxIterations=3, exitCriteria="llama.cpp endpoint loads the model and answers the health check.", failureCriteria="Context/mmap/thread setting still fails after retry budget.", agentEditableParams=["target", "port", "timeoutSec", "contextLength", "mmap", "threads"], frozenParams=["model", "targetFormat", "quantProfile"], variationStrategy="Lower context, disable fragile memory mapping, and retry local process deployment.", rollbackPolicy="Emit fallback report with explicit CPU latency limitation.", sourceEdgeIds=["health-check-optimize-loop-error", "optimize-loop-service-deploy-retry"])
    ]
    return WorkflowGraph(blocks=blocks, edges=edges, loops=loops, failureBlockId="health-check", retryStrategy="Switch to llama.cpp server, lower context to 8k, use GGUF Q4_K_M, and retry with CPU/GPU split disabled.", expectedOutcome="A low-resource GGUF route produces a working local endpoint with transparent latency limitations.")


def _trt_graph() -> WorkflowGraph:
    blocks = [
        block("intent-parser", "intent-parser", 0, 90, {"apiTarget": "gRPC streaming", "qualityFloor": 0.86}),
        block("hardware-probe", "hardware-probe", 260, 90, {"gpuProfile": "8 x H100 80GB", "cuda": "12.4", "diskGb": 1200}),
        block("model-selector", "model-selector", 520, 90, {"model": "Llama-3.1-8B-Instruct", "source": "Hugging Face", "licenseGate": True}),
        block("human-approval", "human-approval", 520, 270, {"reason": "production release", "required": True}),
        block("model-download", "model-download", 790, 90),
        block("model-validate", "model-validate", 1060, 90),
        block("format-convert-trt", "format-convert", 1320, 90, {"targetFormat": "TensorRT-LLM engine", "quantProfile": "AWQ int4"}, "TensorRT Engine Build"),
        block("quantize-optimize", "quantize-optimize", 1580, 90, {"quantization": "AWQ int4", "kvCache": "static cache", "maxModelLength": 32768}),
        block("runtime-selector", "runtime-selector", 1840, 90, {"framework": "TensorRT-LLM", "servingMode": "gRPC streaming", "tensorParallel": 4}),
        block("service-deploy", "service-deploy", 2100, 90, {"target": "Kubernetes", "port": 9000, "replicas": 2}),
        block("health-check", "health-check", 2360, 90, {"endpoint": "grpc://trt-runtime:9000/health", "timeoutSec": 240}),
        block("inference-call", "inference-call", 2620, 90),
        block("throughput-benchmark", "throughput-benchmark", 2880, -40, {"targetTps": 52000, "durationSec": 180}),
        block("quality-eval", "quality-eval", 2880, 140, {"suite": "internal regression prompts", "minimumScore": 0.86}),
        block("rollback-policy", "rollback-policy", 3140, 140, {"policy": "auto rollback", "guardrail": "quality regression"}),
        block("optimize-loop", "optimize-loop", 3400, 90, {"loops": 5, "strategy": "critic-guided retry", "retryBudget": 3}),
        block("final-report", "final-report", 3660, 90),
    ]
    edges = [
        edge("intent-parser", "hardware-probe", "normal", "constraints"),
        edge("hardware-probe", "model-selector", "normal", "H100 profile"),
        edge("model-selector", "human-approval", "human-approval", "release gate"),
        edge("human-approval", "model-download", "normal", "approved"),
        edge("model-selector", "model-download", "normal", "candidate"),
        edge("model-download", "model-validate", "normal", "files"),
        edge("model-validate", "format-convert-trt", "normal", "validated"),
        edge("format-convert-trt", "quantize-optimize", "normal", "engine candidate"),
        edge("quantize-optimize", "runtime-selector", "normal", "engine params"),
        edge("runtime-selector", "service-deploy", "normal", "runtime plan"),
        edge("service-deploy", "health-check", "normal", "endpoint"),
        edge("health-check", "inference-call", "normal", "ready"),
        edge("inference-call", "throughput-benchmark", "parallel", "performance"),
        edge("inference-call", "quality-eval", "parallel", "quality"),
        edge("throughput-benchmark", "quality-eval", "normal", "perf context"),
        edge("quality-eval", "rollback-policy", "rollback", "quality regression", "score < 0.86"),
        edge("rollback-policy", "format-convert-trt", "rollback", "rebuild fp16/int8"),
        edge("rollback-policy", "optimize-loop", "retry", "retry with diff"),
        edge("optimize-loop", "runtime-selector", "retry", "apply scheduler diff"),
        edge("quality-eval", "final-report", "normal", "accepted"),
        edge("optimize-loop", "final-report", "normal", "best engine"),
    ]
    loops = [
        _loop(id="quality-rollback-loop", type="rollback", label="Quality rollback loop", scope="multi-block", entryBlockId="format-convert-trt", exitBlockId="quality-eval", includedBlockIds=["format-convert-trt", "quantize-optimize", "runtime-selector", "service-deploy", "health-check", "inference-call", "throughput-benchmark", "quality-eval", "rollback-policy", "optimize-loop"], maxIterations=5, exitCriteria="Quality score >= 0.86 while TensorRT throughput improvement remains positive.", failureCriteria="Quality regression persists after fp16/int8 rebuild candidates.", agentEditableParams=["quantProfile", "quantization", "kvCache", "tensorParallel", "replicas", "guardrail"], frozenParams=["model", "apiTarget", "productionApproval"], variationStrategy="Rollback unsafe int4 engine settings, rebuild candidate engines, and replay quality gate.", rollbackPolicy="Restore fp16 or SmoothQuant int8 engine before final report.", humanApprovalRequired=True, sourceEdgeIds=["quality-eval-rollback-policy-rollback", "rollback-policy-format-convert-trt-rollback", "rollback-policy-optimize-loop-retry", "optimize-loop-runtime-selector-retry"])
    ]
    return WorkflowGraph(blocks=blocks, edges=edges, loops=loops, failureBlockId="quality-eval", retryStrategy="Rollback int4 engine to fp16 or SmoothQuant int8, keep scheduler changes, rebuild engine, and rerun quality gate.", expectedOutcome="TensorRT-LLM performance path is accepted only after quality regression rollback.")


def _tbench_graph() -> WorkflowGraph:
    blocks = [
        block("tbench-task-intake", "tbench-task-intake", 0, 90),
        block("tbench-sandbox-probe", "tbench-sandbox-probe", 280, 90),
        block("tbench-agent-solve", "tbench-agent-solve", 560, 90, {"maxCommands": 8, "commandTimeoutSec": 120}),
        block("final-report", "final-report", 840, 90, {"artifactStore": "harbor trial logs", "includeReplay": True}),
    ]
    edges = [
        edge("tbench-task-intake", "tbench-sandbox-probe", "normal", "task manifest"),
        edge("tbench-sandbox-probe", "tbench-agent-solve", "normal", "workspace observation"),
        edge("tbench-agent-solve", "tbench-agent-solve", "retry", "repair attempt", "candidate solution fails local verifier"),
        edge("tbench-agent-solve", "final-report", "normal", "accepted candidate"),
    ]
    loops = [
        _loop(
            id="tbench-solve-repair-loop",
            type="repair",
            label="T-Bench solve repair loop",
            scope="block",
            entryBlockId="tbench-agent-solve",
            exitBlockId="tbench-agent-solve",
            includedBlockIds=["tbench-agent-solve"],
            maxIterations=3,
            exitCriteria="The candidate solution passes the in-sandbox verifier or defers cleanly to Harbor's official verifier when no local verifier is present.",
            failureCriteria="The same verifier failure persists after three block-local repair attempts.",
            agentEditableParams=["commands", "patches", "verifyCommand", "strategy"],
            frozenParams=["benchmark", "sandboxBoundary", "taskInstruction"],
            variationStrategy="Use prior command transcript and verifier errors to ask the block-local worker for a smaller repair command set.",
            rollbackPolicy="Keep all command transcripts as artifacts; do not alter the host or global workflow topology.",
            sourceEdgeIds=["tbench-agent-solve-tbench-agent-solve-retry"],
        )
    ]
    return WorkflowGraph(
        blocks=blocks,
        edges=edges,
        loops=loops,
        failureBlockId="tbench-agent-solve",
        retryStrategy="Read the previous Harbor sandbox transcript, patch only task workspace files, rerun verifier, and stop when the task passes.",
        expectedOutcome="Terminal-Bench task is solved inside Harbor sandbox with command transcript and artifacts available to the frontend.",
    )


def select_case(prompt: str, forced_case_id: str | None = None) -> str:
    if forced_case_id in PLANNER_CASES:
        return forced_case_id
    normalized = prompt.lower()
    if any(token in normalized for token in ["terminal-bench", "tbench", "t-bench", "harbor"]):
        return "terminal-bench-harbor"
    if any(token in normalized for token in ["qwen2.5", "qwen/qwen2.5", "qwen2.5-0.5b", "0.5b-instruct", "qwen2.5-0.5b-instruct"]):
        return "qwen2.5-0.5b-autonomous-local"
    if any(token in normalized for token in ["qwen3", "qwen/qwen3", "qwen3-4b", "qwen 3", "from zero", "从零", "3 step", "3step", "三次", "三步"]):
        return "qwen3-4b-autonomous-local"
    if any(token in normalized for token in ["tensorrt", "trt", "\u56de\u6eda"]):
        return "tensorrt-rollback"
    if any(token in normalized for token in ["gguf", "llama.cpp", "cpu", "\u663e\u5b58\u5f88\u5c0f"]):
        return "llamacpp-gguf-fallback"
    if any(token in normalized for token in ["throughput", "tokens/s", "vllm", "\u9ad8\u541e\u5410"]):
        return "vllm-throughput"
    return "local-7b-low-vram"


def graph_for_case(case_id: str) -> WorkflowGraph:
    if case_id == "terminal-bench-harbor":
        return _tbench_graph()
    if case_id == "qwen2.5-0.5b-autonomous-local":
        return _qwen25_autonomous_graph()
    if case_id == "qwen3-4b-autonomous-local":
        return _qwen3_autonomous_graph()
    if case_id == "vllm-throughput":
        return _vllm_graph()
    if case_id == "llamacpp-gguf-fallback":
        return _gguf_graph()
    if case_id == "tensorrt-rollback":
        return _trt_graph()
    return _local_graph()


LOCAL_MODEL_HINTS = (
    "localmodelpath",
    "local_model_path",
    "local model path",
    "local path",
    "skip download",
    "use local model",
    "model already exists",
    "already downloaded",
    "本地已有",
    "本地已经有",
    "本地模型路径",
    "模型路径",
    "已有模型",
    "已下载",
    "不用下载",
    "跳过下载",
)


VALID_AGENT_ENV_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


def _default_local_model_path(model_id: str = "Qwen/Qwen3-4B") -> str:
    workspace = os.getenv("AGENT_EXECUTION_WORKSPACE", "/root/workspace/agentic-ai-infra/runs/autonomous-local").rstrip("/")
    safe_name = model_id.replace("/", "--").replace(":", "-")
    return f"{workspace}/models/{safe_name}"


def _normalize_local_path(path: str) -> str:
    cleaned = path.strip().strip("'\"`").rstrip(".,;，；")
    if re.match(r"^[A-Za-z]:[\\/]", cleaned):
        drive = cleaned[0].lower()
        rest = cleaned[2:].replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}"
    return cleaned


def _extract_local_model_path(prompt: str, model_id: str = "Qwen/Qwen3-4B") -> str | None:
    normalized = prompt.lower()
    if not any(hint in normalized for hint in LOCAL_MODEL_HINTS):
        return None

    patterns = [
        r"(?:localModelPath|local_model_path|model_path|local path|本地模型路径|模型路径)\s*[:=：]\s*([^\s,，;；]+)",
        r"([A-Za-z]:\\[^\s,，;；]+)",
        r"(/(?:root|mnt|home|tmp|workspace)/[^\s,，;；]+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, prompt, flags=re.IGNORECASE)
        if match:
            return _normalize_local_path(match.group(1))
    return _default_local_model_path(model_id)


def _apply_qwen3_local_model_override(graph: WorkflowGraph, local_model_path: str) -> None:
    for block in graph.blocks:
        if block.id == "autonomous-local-deploy":
            block.params = {
                **(block.params or {}),
                "modelSource": "local",
                "localModelPath": local_model_path,
            }


def _apply_autonomous_agent_directives(graph: WorkflowGraph, directives: dict | None) -> list[str]:
    if not isinstance(directives, dict):
        return []
    autonomous = directives.get("autonomousLocal")
    if not isinstance(autonomous, dict):
        return []

    allowed_keys = {
        "modelId",
        "modelSource",
        "localModelPath",
        "envName",
        "isolateEnvPerRun",
        "pythonVersion",
        "port",
        "maxModelLen",
        "gpuMemoryUtilization",
        "runtimePackages",
        "prompt",
        "reuseExistingEnv",
        "optimizationSteps",
        "benchmarkRequests",
    }
    applied: list[str] = []
    for block in graph.blocks:
        if block.id != "autonomous-local-deploy":
            continue
        params = dict(block.params or {})
        for key in allowed_keys:
            if key not in autonomous or autonomous[key] is None or autonomous[key] == "":
                continue
            value = autonomous[key]
            if key == "envName":
                env_name = str(value).strip()
                if not VALID_AGENT_ENV_NAME.match(env_name):
                    continue
                params["envName"] = env_name
                if "isolateEnvPerRun" not in autonomous:
                    params["isolateEnvPerRun"] = False
                applied.append(f"envName={env_name}")
            elif key == "modelSource":
                model_source = str(value).strip().lower()
                if model_source in {"huggingface", "modelscope", "local"}:
                    params["modelSource"] = model_source
                    applied.append(f"modelSource={model_source}")
            elif key in {"port", "maxModelLen", "optimizationSteps", "benchmarkRequests"}:
                try:
                    params[key] = int(value)
                    applied.append(f"{key}={params[key]}")
                except (TypeError, ValueError):
                    continue
            elif key == "gpuMemoryUtilization":
                try:
                    params[key] = float(value)
                    applied.append(f"{key}={params[key]}")
                except (TypeError, ValueError):
                    continue
            elif key in {"isolateEnvPerRun", "reuseExistingEnv"}:
                if isinstance(value, str):
                    params[key] = value.strip().lower() in {"1", "true", "yes", "on"}
                else:
                    params[key] = bool(value)
                applied.append(f"{key}={params[key]}")
            elif key == "localModelPath":
                local_path = _normalize_local_path(str(value))
                if local_path.startswith(("/root/workspace", "/mnt/c/Users/407407")):
                    params["localModelPath"] = local_path
                    applied.append(f"localModelPath={local_path}")
            else:
                params[key] = str(value)
                applied.append(f"{key}={params[key]}")
        if params.get("modelSource") == "local" and not str(params.get("localModelPath") or "").strip():
            params["localModelPath"] = _default_local_model_path(str(params.get("modelId", "Qwen/Qwen3-4B")))
            applied.append(f"localModelPath={params['localModelPath']}")
        block.params = params
    return applied


def block_definition(type_: str) -> WorkflowBlockDefinition:
    return WORKFLOW_BLOCK_DEFINITIONS[type_]


def hydrated_params(block_spec: WorkflowBlockSpec) -> dict:
    definition = block_definition(block_spec.type)
    return {**definition.defaultParams, **(block_spec.params or {})}


def edge_contracts(graph: WorkflowGraph) -> list[EdgeDataContract]:
    contracts: list[EdgeDataContract] = []
    blocks = {item.id: item for item in graph.blocks}
    for item in graph.edges:
        source = blocks.get(item.source)
        target = blocks.get(item.target)
        produced = block_definition(source.type).outputs if source else []
        consumed = block_definition(target.type).inputs if target else []
        contracts.append(
            EdgeDataContract(
                edgeId=item.id,
                payloadSchema={"type": "object", "required": produced[:1], "properties": {name: {"type": "artifact-ref"} for name in produced}},
                producedArtifacts=produced,
                consumedArtifacts=consumed,
                metrics=["latency", "quality", "throughput"] if item.kind in {"condition", "retry", "rollback"} else [],
                errorRefs=["ErrorTrace"] if item.kind in {"error", "retry", "rollback"} else [],
            )
        )
    return contracts


def build_planner_result(prompt: str, forced_case_id: str | None = None, agent_directives: dict | None = None) -> PlannerResult:
    agent_case_id = agent_directives.get("caseId") if isinstance(agent_directives, dict) else None
    case_id = forced_case_id if forced_case_id in PLANNER_CASES else str(agent_case_id) if agent_case_id in PLANNER_CASES else select_case(prompt)
    case = PLANNER_CASES[case_id]
    graph = graph_for_case(case_id)
    autonomous_model_id = "Qwen/Qwen2.5-0.5B-Instruct" if case_id == "qwen2.5-0.5b-autonomous-local" else "Qwen/Qwen3-4B"
    is_autonomous_case = case_id in {"qwen3-4b-autonomous-local", "qwen2.5-0.5b-autonomous-local"}
    local_model_path = _extract_local_model_path(prompt, autonomous_model_id) if is_autonomous_case and not agent_directives else None
    if local_model_path:
        _apply_qwen3_local_model_override(graph, local_model_path)
    agent_param_notes = _apply_autonomous_agent_directives(graph, agent_directives) if is_autonomous_case else []
    edge_counts = Counter(edge.kind for edge in graph.edges)
    branches = [f"{kind}: {count}" for kind, count in sorted(edge_counts.items())]
    summary = [
        f"Intent: {case['intent']}",
        f"Generated {len(graph.blocks)} blocks and {len(graph.edges)} semantic edges.",
        f"Primary retry target: {graph.failureBlockId}.",
    ]
    constraints = _constraints(case_id)
    recommendations = _recommendations(case_id)
    if local_model_path:
        summary.append(f"Local model directive: use {local_model_path}.")
        constraints.append(f"Use existing local {autonomous_model_id} model path and skip model download.")
        recommendations.append("Verify the local model directory contains all required shards before launching vLLM.")
    if agent_param_notes:
        summary.append(f"Planner agent applied params: {', '.join(agent_param_notes[:6])}.")
        constraints.append("Use planner-agent extracted autonomous-local parameters instead of keyword-derived prompt parsing.")
        if any(note.startswith("envName=") for note in agent_param_notes):
            env_name = next(note.split("=", 1)[1] for note in agent_param_notes if note.startswith("envName="))
            recommendations.append(f"After Run, verify with `conda env list` that {env_name} exists.")
    return PlannerResult(
        id=case_id,
        title=case["title"],
        prompt=prompt.strip() or case["prompt"],
        summary=summary,
        constraints=constraints,
        recommendations=recommendations,
        risks=[case["risk"], graph.retryStrategy],
        branches=branches,
        graph=graph,
    )


def _constraints(case_id: str) -> list[str]:
    if case_id == "qwen3-4b-autonomous-local":
        return ["Qwen3-4B", "from-zero local deployment", "vLLM 0.11 runtime packages", "OpenAI-compatible endpoint", "three optimization steps"]
    if case_id == "vllm-throughput":
        return ["OpenAI-compatible API", "multi-GPU H100 profile", "throughput target over tail latency", "parallel benchmark gates"]
    if case_id == "llamacpp-gguf-fallback":
        return ["CPU or very low VRAM", "GGUF artifact required", "local process deployment", "latency is informative rather than blocking"]
    if case_id == "tensorrt-rollback":
        return ["TensorRT-LLM engine build", "production approval gate", "quality floor >= 0.86", "rollback on quantization regression"]
    return ["Chinese chat model", "OpenAI-compatible HTTP", "single local machine", "VRAM-saving quantization path"]


def _recommendations(case_id: str) -> list[str]:
    if case_id == "qwen3-4b-autonomous-local":
        return ["Retrieve current vLLM/Qwen install guidance first", "Run the deployment through the autonomous local block runtime", "Keep all logs and benchmark candidates as artifacts"]
    if case_id == "vllm-throughput":
        return ["Use vLLM with tensor parallelism", "Run latency and throughput benchmarks in parallel", "Tune scheduler and cache settings inside retry loop"]
    if case_id == "llamacpp-gguf-fallback":
        return ["Convert to GGUF Q4_K_M", "Deploy llama.cpp server locally", "Keep final report explicit about CPU latency tradeoffs"]
    if case_id == "tensorrt-rollback":
        return ["Build TensorRT-LLM engine", "Measure throughput before quality gate", "Rollback int4 settings when regression appears"]
    return ["Start with Qwen2.5-7B-Instruct", "Use AWQ int4 plus bounded context", "Keep llama.cpp GGUF fallback branch attached"]
