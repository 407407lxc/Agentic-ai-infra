from __future__ import annotations

from typing import Any, Callable

from .autonomous_local import AutonomousLocalDeploymentRuntime
from .models import (
    AgentInstruction,
    AgentStep,
    ArtifactRef,
    AutonomousLocalRunRequest,
    BlockAgentPlan,
    BlockInput,
    BlockResult,
    ErrorTrace,
    ParamDecision,
    PlanPatch,
    RetrievalRequest,
    WorkflowAdapter,
    WorkflowBlockSpec,
)
from .llm_provider import AgentModelClient
from .presets import block_definition, hydrated_params
from .retrieval import OnlineRetrievalService
from .skills import SkillRegistry
from .tool_router import ToolAdapterRouter


ProgressCallback = Callable[[dict[str, Any]], None]


def _adapter_for(block: WorkflowBlockSpec) -> WorkflowAdapter:
    return block.adapter or block_definition(block.type).adapter


def _params_for(block: WorkflowBlockSpec) -> dict[str, Any]:
    return hydrated_params(block)


def _instruction(
    id_: str,
    title: str,
    adapter: WorkflowAdapter,
    text: str,
    params_used: list[str],
    checks: list[str],
    failure_modes: list[str],
    expected_output: str,
    command_template: str | None = None,
) -> AgentInstruction:
    return AgentInstruction(
        id=id_,
        title=title,
        adapter=adapter,
        instruction=text,
        commandTemplate=command_template,
        paramsUsed=params_used,
        checks=checks,
        failureModes=failure_modes,
        expectedOutput=expected_output,
    )


def _step(
    id_: str,
    title: str,
    purpose: str,
    adapter: WorkflowAdapter,
    text: str,
    params_used: list[str],
    checks: list[str],
    failure_modes: list[str],
    expected_output: str,
    instructions: list[AgentInstruction],
) -> AgentStep:
    return AgentStep(
        id=id_,
        title=title,
        purpose=purpose,
        adapter=adapter,
        instruction=text,
        paramsUsed=params_used,
        expectedOutput=expected_output,
        checks=checks,
        failureModes=failure_modes,
        editableByDirective=True,
        instructions=instructions,
    )


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]


def _bool_param(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return default


def _int_param(value: Any, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def _float_param(value: Any, default: float, minimum: float | None = None, maximum: float | None = None) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def _csv_list(value: Any) -> list[str]:
    if isinstance(value, str):
        items: list[str] = []
        for raw in value.split(","):
            item = raw.strip()
            if not item:
                continue
            if items and item[0] in {"<", ">", "=", "!", "~"}:
                items[-1] = f"{items[-1]},{item}"
            else:
                items.append(item)
        return items
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _artifact_refs_from_outputs(outputs: dict[str, Any]) -> list[ArtifactRef]:
    refs: list[ArtifactRef] = []
    for raw in outputs.get("artifacts", []) if isinstance(outputs.get("artifacts"), list) else []:
        if isinstance(raw, dict):
            try:
                refs.append(ArtifactRef(**raw))
            except Exception:  # noqa: BLE001 - ignore malformed worker annotations.
                pass
    autonomous = outputs.get("autonomousLocal")
    if isinstance(autonomous, dict):
        for raw in autonomous.get("artifacts", []) if isinstance(autonomous.get("artifacts"), list) else []:
            if isinstance(raw, dict):
                try:
                    refs.append(ArtifactRef(**raw))
                except Exception:  # noqa: BLE001
                    pass
    return refs


class BlockPlannerAgent:
    def __init__(self, agent_model: AgentModelClient | None = None, skill_registry: SkillRegistry | None = None) -> None:
        self.agent_model = agent_model or AgentModelClient()
        self.skill_registry = skill_registry or SkillRegistry()

    def plan(self, block: WorkflowBlockSpec, planner_title: str, failure_strategy: str | None = None) -> BlockAgentPlan:
        definition = block_definition(block.type)
        params = _params_for(block)
        adapter = _adapter_for(block)
        if block.type == "autonomous-local-deploy":
            base = self._autonomous_local_plan(block, planner_title)
        elif block.type == "service-deploy":
            base = self._deploy_plan(block, planner_title)
        elif "benchmark" in block.type or "eval" in block.type or "test" in block.type:
            base = self._benchmark_plan(block, planner_title)
        else:
            base = self._generic_plan(block, planner_title)
            if failure_strategy:
                base.failurePlan = [failure_strategy, *base.failurePlan]
            if not base.managedParams and params:
                base.managedParams = self._managed_params(params)
            if not base.assumptions:
                base.assumptions = [f"Planner case: {planner_title}", f"Adapter boundary: {adapter}"]
        base = self._with_model_plan(block, planner_title, base)
        return self._with_skills(block, base)

    def _with_skills(self, block: WorkflowBlockSpec, plan: BlockAgentPlan) -> BlockAgentPlan:
        selected: dict[str, str] = {}
        fallback = self.skill_registry.primary_for_block(block.type)
        for step in plan.steps:
            step_skill = self.skill_registry.primary_for_block(block.type, step.adapter) or fallback
            if step_skill:
                step.skillIds = [step_skill.id]
                selected[step_skill.id] = step_skill.name
            for instruction in step.instructions:
                skill = self.skill_registry.primary_for_block(block.type, instruction.adapter) or step_skill or fallback
                if skill:
                    instruction.skillId = skill.id
                    instruction.skillName = skill.name
                    selected[skill.id] = skill.name
        plan.skills = sorted(selected)
        if selected:
            plan.assumptions.append(f"Skill catalog selected: {', '.join(plan.skills[:4])}")
        return plan

    def _managed_params(self, params: dict[str, Any]) -> list[ParamDecision]:
        return [
            ParamDecision(key=key, value=value, ownership="agent-managed", reason="Selected from planner constraints and block defaults.")
            for key, value in list(params.items())[:4]
        ]

    def _with_model_plan(self, block: WorkflowBlockSpec, planner_title: str, base: BlockAgentPlan) -> BlockAgentPlan:
        response = self.agent_model.chat_json(
            agent="block_planner",
            task="Improve the block-local plan without changing block id, adapter safety mode, or output schema.",
            payload={
                "plannerTitle": planner_title,
                "block": block.model_dump(mode="json"),
                "basePlan": base.model_dump(mode="json"),
                "runtime": "Tools are routed by block-local runtime; autonomous-local deploy executes the local runbook directly.",
            },
            schema_hint={"goal": "string", "strategy": "string", "assumptions": ["string"], "failurePlan": ["string"]},
            fallback={},
        )
        if not response:
            return base
        if isinstance(response.get("goal"), str) and response["goal"].strip():
            base.goal = response["goal"].strip()
        if isinstance(response.get("strategy"), str) and response["strategy"].strip():
            base.strategy = response["strategy"].strip()
        assumptions = _string_list(response.get("assumptions"))
        if assumptions:
            base.assumptions = assumptions[:8]
        failure_plan = _string_list(response.get("failurePlan"))
        if failure_plan:
            base.failurePlan = failure_plan[:8]
        base.assumptions.append(f"Agent model provider: {self.agent_model.settings.provider}/{self.agent_model.settings.model}")
        return base

    def _generic_plan(self, block: WorkflowBlockSpec, planner_title: str) -> BlockAgentPlan:
        definition = block_definition(block.type)
        label = block.label or definition.label
        adapter = _adapter_for(block)
        params = _params_for(block)
        keys = list(params)[:5]
        return BlockAgentPlan(
            blockId=block.id,
            goal=f"Complete {label} and emit typed artifacts for downstream blocks.",
            strategy=f"Use the {adapter} adapter boundary in simulated mode, validate preconditions, run the operation, and publish telemetry.",
            assumptions=[f"Planner case: {planner_title}", f"Block category: {definition.category}", f"Inputs available: {', '.join(definition.inputs) or 'none'}"],
            managedParams=self._managed_params(params),
            steps=[
                _step(
                    f"{block.id}-prepare",
                    "Prepare inputs",
                    "Resolve required artifacts and parameter defaults.",
                    adapter,
                    "Collect upstream artifacts and normalize block parameters before execution.",
                    keys[:4],
                    ["required inputs are present", "parameter schema is valid"],
                    ["missing artifact", "invalid parameter"],
                    f"{label}InputBundle",
                    [
                        _instruction(
                            f"{block.id}-prepare-inputs",
                            "Build input bundle",
                            adapter,
                            "Map upstream artifact references to adapter-ready input fields.",
                            keys[:4],
                            ["all required input ports are satisfied"],
                            ["missing upstream artifact"],
                            "InputBundle",
                        )
                    ],
                ),
                _step(
                    f"{block.id}-execute",
                    "Execute adapter operation",
                    "Run the core capability behind this block.",
                    adapter,
                    "Call the block adapter with normalized params and collect logs, metrics, and artifacts.",
                    keys,
                    ["adapter call returns a structured result", "telemetry is attached"],
                    ["adapter timeout", "runtime error"],
                    definition.outputs[0] if definition.outputs else "BlockResult",
                    [
                        _instruction(
                            f"{block.id}-adapter-call",
                            "Adapter call",
                            adapter,
                            "Execute the simulated adapter call and record the future integration boundary.",
                            keys,
                            ["adapter returns success or typed error"],
                            ["adapter timeout", "typed error"],
                            definition.outputs[0] if definition.outputs else "BlockResult",
                        )
                    ],
                ),
                _step(
                    f"{block.id}-publish",
                    "Publish artifacts",
                    "Emit typed outputs for downstream workflow blocks.",
                    "rest",
                    "Publish result metadata, artifact references, metrics, and replay information.",
                    [],
                    ["output artifact type matches contract", "run event is stored"],
                    ["artifact write failure"],
                    ", ".join(definition.outputs) or "ArtifactRef",
                    [
                        _instruction(
                            f"{block.id}-emit-result",
                            "Emit result event",
                            "rest",
                            "Append a block-complete event with artifact references and metric snapshots.",
                            [],
                            ["event is linked to runId and blockId"],
                            ["event stream unavailable"],
                            "ExecutionEvent",
                        )
                    ],
                ),
            ],
            failurePlan=["Emit typed ErrorTrace", "Ask repair agent for patch candidates", "Apply scoped directive or retry policy if approved"],
        )

    def _autonomous_local_plan(self, block: WorkflowBlockSpec, planner_title: str) -> BlockAgentPlan:
        params = _params_for(block)
        keys = list(params)[:8]
        model_id = str(params.get("modelId", "Qwen/Qwen3-4B"))
        env_name = str(params.get("envName", "qwen3-4b-vllm-agent"))
        port = int(params.get("port", 8013))
        optimization_steps = int(params.get("optimizationSteps", 3))
        return BlockAgentPlan(
            blockId=block.id,
            goal=f"Deploy {model_id} locally through the vLLM runbook and publish a tested endpoint artifact.",
            strategy=(
                "Compile upstream retrieval memory into a fixed allowlisted runbook: conda env, runtime packages, model snapshot, "
                "vLLM server, OpenAI health check, smoke inference, and bounded optimization candidates."
            ),
            assumptions=[f"Planner case: {planner_title}", "Global layer owns topology only; this block owns local deployment commands.", "The local runbook executes directly from backend runtime settings."],
            managedParams=self._managed_params(params),
            steps=[
                _step(
                    f"{block.id}-compile-runbook",
                    "Compile local runbook",
                    "Normalize model source, environment, packages, endpoint, and retrieval instructions.",
                    "python",
                    "Build the bounded AutonomousLocalRunRequest from block params and upstream retrieval memory.",
                    keys,
                    ["model source is explicit", "conda env name is safe", "port is local-only"],
                    ["unsafe env name", "missing local model path", "unsupported Python version"],
                    "AutonomousLocalRunRequest",
                    [
                        _instruction(
                            f"{block.id}-request",
                            "Create deployment request",
                            "python",
                            f"Prepare env={env_name}, model={model_id}, port={port}, optimizationSteps={optimization_steps}.",
                            keys,
                            ["request validates against Pydantic schema"],
                            ["invalid request"],
                            "AutonomousLocalRunRequest",
                            "AutonomousLocalRunRequest(...)",
                        )
                    ],
                ),
                _step(
                    f"{block.id}-execute-runbook",
                    "Execute deployment runbook",
                    "Create conda environment, install vLLM dependencies, download model files, and launch vLLM.",
                    "python",
                    "Invoke the constrained autonomous local runtime; it executes only allowlisted conda and endpoint probe actions.",
                    keys,
                    ["commands are allowlisted", "all side effects require approval", "/v1/models becomes reachable"],
                    ["conda failure", "download failure", "vLLM load failure", "health timeout"],
                    "serving endpoint",
                    [
                        _instruction(
                            f"{block.id}-runtime",
                            "Run allowlisted local runtime",
                            "python",
                            "Execute conda/pip/download/vLLM/health/inference steps and preserve per-step logs.",
                            keys,
                            ["run summary is written", "server pid and logs are recorded"],
                            ["runtime error", "OOM", "network timeout"],
                            "AutonomousLocalRunResponse",
                            "autonomous_local_runtime.run(request)",
                        )
                    ],
                ),
                _step(
                    f"{block.id}-optimize-report",
                    "Optimize and report",
                    "Run bounded benchmark candidates and emit a structured artifact for the global orchestrator.",
                    "rest",
                    "Call the local OpenAI-compatible endpoint for smoke and optimization measurements, then publish BlockResult.",
                    ["optimizationSteps", "benchmarkRequests", "prompt"],
                    ["optimization result count matches request when endpoint is healthy", "artifact references run.json"],
                    ["benchmark request failed", "artifact write failed"],
                    "deployment benchmark report",
                    [
                        _instruction(
                            f"{block.id}-bench",
                            "Measure optimization candidates",
                            "rest",
                            "Run repeated chat completions against /v1/chat/completions and record p50/p95/token usage.",
                            ["optimizationSteps", "benchmarkRequests"],
                            ["latency metrics are numeric", "sample usage is captured"],
                            ["endpoint unavailable"],
                            "optimization report",
                        )
                    ],
                ),
            ],
            failurePlan=["Return AUTONOMOUS_LOCAL_DEPLOY_FAILED", "Let loop policy retry this block with safer params", "Preserve run.json and server log artifacts"],
        )

    def _deploy_plan(self, block: WorkflowBlockSpec, planner_title: str) -> BlockAgentPlan:
        params = _params_for(block)
        target = str(params.get("target", "Docker"))
        port = int(params.get("port", 8000))
        return BlockAgentPlan(
            blockId=block.id,
            goal="Start an inference endpoint that can be called by downstream tests.",
            strategy=f"Prefer {target}; keep launch parameters conservative unless a directive requests throughput-first behavior.",
            assumptions=[f"Planner case: {planner_title}", f"Endpoint port: {port}", "Runtime route is provided by upstream RuntimePlan."],
            managedParams=[
                ParamDecision(key="target", value=target, ownership="agent-managed", reason="Derived from deployment preference and risk posture."),
                ParamDecision(key="port", value=port, ownership="agent-managed", reason="Chosen to match compatible health and chat routes."),
                ParamDecision(key="replicas", value=int(params.get("replicas", 1)), ownership="agent-managed", reason="Single replica is safer for local execution until scaling is approved."),
                ParamDecision(key="host", value="127.0.0.1", ownership="agent-managed", reason="Local-only exposure is safer until a human approves public access."),
            ],
            steps=[
                _step(
                    f"{block.id}-resolve-target",
                    "Resolve runtime target",
                    "Decide whether this block should use local process, Docker, or Kubernetes execution.",
                    "internal",
                    "Use workflow constraints, directives, and hardware profile to finalize execution target.",
                    ["target", "replicas"],
                    ["target is supported", "dangerous exposure is gated"],
                    ["unsupported target", "approval required"],
                    "DeploymentTarget",
                    [
                        _instruction(
                            f"{block.id}-target-policy",
                            "Apply target policy",
                            "internal",
                            "Compile user directives into deployment target constraints before launch instructions.",
                            ["target", "replicas"],
                            ["public exposure is not enabled without approval"],
                            ["policy conflict"],
                            "TargetPolicy",
                        )
                    ],
                ),
                _step(
                    f"{block.id}-derive-launch",
                    "Derive launch parameters",
                    "Generate a launch config from RuntimePlan and HardwareProfile.",
                    "python",
                    "Derive memory-safe launch parameters and explain agent-managed defaults.",
                    ["port", "target", "replicas"],
                    ["estimated memory fits", "port is valid"],
                    ["OOM risk", "invalid port"],
                    "LaunchConfig",
                    [
                        _instruction(
                            f"{block.id}-launch-template",
                            "Build launch command",
                            "shell",
                            "Render the runtime launch command from model path, runtime plan, and deployment target.",
                            ["port", "target"],
                            ["command contains model path", "command binds expected port"],
                            ["missing model path", "port occupied"],
                            "CommandTemplate",
                            "python -m vllm.entrypoints.openai.api_server --model {model_path} --host 127.0.0.1 --port {port} --dtype {dtype} --max-model-len {max_model_len}",
                        )
                    ],
                ),
                _step(
                    f"{block.id}-start-service",
                    "Start service",
                    "Launch the endpoint and wait for the runtime process to accept traffic.",
                    _adapter_for(block),
                    "Start the selected deployment target in simulated mode and attach process metadata to telemetry.",
                    ["target", "port", "replicas"],
                    ["process is represented", "port reservation is represented in runtime state"],
                    ["port occupied", "container start failed", "model load timeout"],
                    "EndpointRef",
                    [
                        _instruction(
                            f"{block.id}-start-command",
                            "Execute start command",
                            _adapter_for(block),
                            "Run the launch command in simulated mode and capture stdout, stderr, and runtime metadata.",
                            ["target", "port"],
                            ["startup event is emitted"],
                            ["start timeout", "runtime error"],
                            "EndpointRef",
                        )
                    ],
                ),
                _step(
                    f"{block.id}-health-probe",
                    "Probe health endpoint",
                    "Confirm model load and API readiness before downstream tests run.",
                    "rest",
                    "Poll the health endpoint until it returns a model list or a typed failure.",
                    ["port"],
                    ["/v1/models responds", "model id matches selected model"],
                    ["health timeout", "schema mismatch"],
                    "HealthyEndpointRef",
                    [
                        _instruction(
                            f"{block.id}-probe-models",
                            "Call model list route",
                            "rest",
                            "Probe the OpenAI-compatible model list endpoint and normalize the response.",
                            ["port"],
                            ["HTTP 200", "model id present"],
                            ["connection refused", "invalid schema"],
                            "HealthCheckReport",
                            "GET http://127.0.0.1:{port}/v1/models",
                        )
                    ],
                ),
            ],
            failurePlan=["OOM -> reduce max_model_len or switch fallback runtime", "Port occupied -> propose another local port", "Public exposure -> require human approval before binding 0.0.0.0"],
        )

    def _benchmark_plan(self, block: WorkflowBlockSpec, planner_title: str) -> BlockAgentPlan:
        definition = block_definition(block.type)
        params = _params_for(block)
        target = params.get("targetP95Ms", params.get("targetTps", params.get("minimumScore", "score target")))
        keys = list(params)
        return BlockAgentPlan(
            blockId=block.id,
            goal=f"Measure {block.label or definition.label} and decide whether the workflow should continue, retry, or rollback.",
            strategy="Run a bounded simulated benchmark, normalize scorecards, and preserve traces for the optimizer agent.",
            assumptions=[f"Planner case: {planner_title}", f"Target threshold: {target}", "EndpointRef is healthy before benchmark starts."],
            managedParams=[
                *self._managed_params(params),
                ParamDecision(key="sampleWindow", value="bounded 120s", ownership="system-derived", reason="Bounded sample window keeps phase-one runs fast."),
            ],
            steps=[
                _step(
                    f"{block.id}-prepare-suite",
                    "Prepare benchmark suite",
                    "Select prompts, concurrency, duration, and acceptance thresholds.",
                    "python",
                    "Create a benchmark manifest from EndpointRef and planner constraints.",
                    keys,
                    ["prompt set is non-empty", "thresholds are numeric"],
                    ["empty prompt set", "invalid threshold"],
                    "BenchmarkManifest",
                    [
                        _instruction(f"{block.id}-manifest", "Build benchmark manifest", "python", "Generate a compact benchmark manifest.", keys, ["manifest includes endpoint and thresholds"], ["missing endpoint"], "BenchmarkManifest")
                    ],
                ),
                _step(
                    f"{block.id}-run-suite",
                    "Run benchmark",
                    "Collect scorecard metrics and raw traces.",
                    "python",
                    "Execute the simulated benchmark and stream metric snapshots.",
                    keys,
                    ["metric event emitted", "scorecard has pass/fail decision"],
                    ["timeout", "endpoint unavailable"],
                    "BenchmarkReport",
                    [
                        _instruction(f"{block.id}-metric-stream", "Stream metric snapshot", "websocket", "Emit p95, throughput, pass-rate, and cost proxy metrics.", keys, ["metric keys are normalized"], ["metric stream dropped"], "MetricEvent")
                    ],
                ),
                _step(
                    f"{block.id}-gate",
                    "Evaluate gate",
                    "Convert benchmark result into continue, retry, or rollback decision.",
                    "internal",
                    "Compare scorecard against target threshold and create ErrorTrace or ConfigDiff if needed.",
                    keys,
                    ["decision is one of pass/retry/rollback"],
                    ["threshold miss", "quality regression"],
                    "GateDecision",
                    [
                        _instruction(f"{block.id}-decision", "Create gate decision", "internal", "Generate a typed decision for downstream Optimize Loop or Final Report.", keys, ["failure includes patch hint"], ["ambiguous result"], "GateDecision")
                    ],
                ),
            ],
            failurePlan=["Target miss -> send ErrorTrace to Optimize Loop", "Quality regression -> route to Rollback Policy", "Endpoint error -> retry Health Check first"],
        )


class WorkerAgent:
    def __init__(
        self,
        router: ToolAdapterRouter | None = None,
        agent_model: AgentModelClient | None = None,
        skill_registry: SkillRegistry | None = None,
        retrieval_service: OnlineRetrievalService | None = None,
        autonomous_local_runtime: AutonomousLocalDeploymentRuntime | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        self.router = router or ToolAdapterRouter(skill_registry)
        self.agent_model = agent_model or AgentModelClient()
        self.retrieval_service = retrieval_service
        self.autonomous_local_runtime = autonomous_local_runtime
        self.progress_callback = progress_callback

    def run(self, input_: BlockInput, plan: BlockAgentPlan) -> tuple[dict[str, Any], dict[str, str | int | float], list[str]]:
        if input_.block.type == "docs-retrieval":
            return self._run_retrieval(input_, plan)
        if input_.block.type == "autonomous-local-deploy":
            return self._run_autonomous_local_deploy(input_, plan)

        params = _params_for(input_.block)
        step = plan.steps[min(1, len(plan.steps) - 1)]
        skill_id = step.skillIds[0] if step.skillIds else (plan.skills[0] if plan.skills else None)
        call = self.router.route(adapter=_adapter_for(input_.block), action=step.title, params=params, block_id=input_.block.id, skill_id=skill_id)
        metrics: dict[str, str | int | float] = {"adapterSimulated": int(call.simulated), "requiresApproval": int(call.requiresApproval), "skillSelected": int(bool(call.skillId))}
        if "benchmark" in input_.block.type:
            metrics.update({"passRate": 0.96, "p95Ms": int(params.get("targetP95Ms", 240)) + 18, "tps": int(params.get("targetTps", 2400))})
        if "eval" in input_.block.type or "test" in input_.block.type:
            metrics.setdefault("passRate", 0.96)
            metrics.setdefault("quality", float(params.get("minimumScore", 0.84)) + 0.02)
        outputs = {
            "blockId": input_.block.id,
            "adapterCall": call.model_dump(mode="json"),
            "contract": block_definition(input_.block.type).outputs,
            "skills": plan.skills,
            "simulated": True,
        }
        hints = [call.summary]
        model_response = self.agent_model.chat_json(
            agent="worker",
            task="Summarize the worker action and annotate structured outputs. Do not request real execution.",
            payload={
                "blockInput": input_.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "adapterCall": call.model_dump(mode="json"),
            },
            schema_hint={"summary": "string", "outputAnnotations": "object", "nextHints": ["string"]},
            fallback={},
        )
        if model_response:
            metrics["agentModelUsed"] = 1
            outputs["modelWorker"] = {
                "provider": self.agent_model.settings.provider,
                "model": self.agent_model.settings.model,
                "response": model_response,
            }
            if isinstance(model_response.get("summary"), str):
                hints.append(model_response["summary"])
            hints.extend(_string_list(model_response.get("nextHints"))[:3])
        else:
            metrics["agentModelUsed"] = 0
        return outputs, metrics, hints

    def _run_retrieval(self, input_: BlockInput, plan: BlockAgentPlan) -> tuple[dict[str, Any], dict[str, str | int | float], list[str]]:
        params = _params_for(input_.block)
        step = plan.steps[min(1, len(plan.steps) - 1)]
        skill_id = step.skillIds[0] if step.skillIds else (plan.skills[0] if plan.skills else "docs.search.online")
        if params.get("url"):
            skill_id = "docs.fetch.url"
        call = self.router.route(adapter=_adapter_for(input_.block), action="Search online documentation", params=params, block_id=input_.block.id, skill_id=skill_id)
        query = str(params.get("query") or params.get("sourceHint") or input_.globalConstraints.get("expectedOutcome") or "vLLM installation CUDA PyTorch")
        url_value = params.get("url")
        max_results = int(params.get("maxResults", 5))
        max_bytes = int(params.get("maxBytes", 250_000))
        if not self.retrieval_service:
            return (
                {
                    "blockId": input_.block.id,
                    "adapterCall": call.model_dump(mode="json"),
                    "contract": block_definition(input_.block.type).outputs,
                    "skills": plan.skills,
                    "simulated": True,
                    "retrieval": {"query": query, "online": False, "warning": "retrieval service is not configured"},
                },
                {"adapterSimulated": 1, "requiresApproval": int(call.requiresApproval), "skillSelected": int(bool(call.skillId)), "onlineSources": 0, "keyInstructions": 0},
                ["Retrieval service is not configured; downstream blocks should not rely on online evidence."],
            )

        retrieval = self.retrieval_service.retrieve(
            RetrievalRequest(
                query=query,
                url=str(url_value) if url_value else None,
                purpose="Resolve current environment, installation, serving, and verification guidance for this workflow.",
                workflowId=input_.workflowId,
                runId=input_.runId,
                blockId=input_.block.id,
                maxResults=max(1, min(max_results, 8)),
                maxBytes=max(8_192, min(max_bytes, 1_000_000)),
                remember=True,
            )
        )
        outputs = {
            "blockId": input_.block.id,
            "adapterCall": call.model_dump(mode="json"),
            "contract": block_definition(input_.block.type).outputs,
            "skills": plan.skills,
            "simulated": False,
            "retrieval": retrieval.model_dump(mode="json"),
            "sources": [source.model_dump(mode="json") for source in retrieval.sources],
            "keyInstructions": [instruction.model_dump(mode="json") for instruction in retrieval.keyInstructions],
        }
        metrics: dict[str, str | int | float] = {
            "adapterSimulated": int(call.simulated),
            "requiresApproval": int(call.requiresApproval),
            "skillSelected": int(bool(call.skillId)),
            "onlineSources": len(retrieval.sources),
            "keyInstructions": len(retrieval.keyInstructions),
            "downloadedBytes": sum(source.downloadedBytes for source in retrieval.sources),
        }
        hints = [f"Retrieved {len(retrieval.sources)} online source(s) and stored {len(retrieval.keyInstructions)} key instruction(s) in retrieval memory."]
        hints.extend(instruction.text for instruction in retrieval.keyInstructions[:3])
        return outputs, metrics, hints

    def _run_autonomous_local_deploy(self, input_: BlockInput, plan: BlockAgentPlan) -> tuple[dict[str, Any], dict[str, str | int | float], list[str]]:
        params = _params_for(input_.block)
        step = plan.steps[min(1, len(plan.steps) - 1)]
        skill_id = step.skillIds[0] if step.skillIds else (plan.skills[0] if plan.skills else "runtime.deploy.autonomous_local")
        call = self.router.route(adapter=_adapter_for(input_.block), action="Execute autonomous local deployment runbook", params=params, block_id=input_.block.id, skill_id=skill_id)
        if not self.autonomous_local_runtime:
            return (
                {
                    "blockId": input_.block.id,
                    "adapterCall": call.model_dump(mode="json"),
                    "contract": block_definition(input_.block.type).outputs,
                    "skills": plan.skills,
                    "simulated": True,
                    "autonomousLocal": {"status": "error", "message": "autonomous local runtime is not configured"},
                },
                {"adapterSimulated": 1, "requiresApproval": 0, "skillSelected": int(bool(call.skillId)), "runtimeStatus": "error", "optimizationSteps": 0},
                ["Autonomous local runtime is not configured; wire it into BlockLocalAgentRuntime."],
            )

        source = str(params.get("modelSource", "modelscope")).strip().lower()
        if source not in {"huggingface", "modelscope", "local"}:
            source = "modelscope"
        env_name = str(params.get("envName", "qwen3-4b-vllm-agent"))
        if _bool_param(params.get("isolateEnvPerRun"), True):
            suffix = "".join(ch for ch in input_.runId[-8:] if ch.isalnum() or ch in {"-", "_"})
            env_name = f"{env_name}-{suffix}"
        request = AutonomousLocalRunRequest(
            modelId=str(params.get("modelId", "Qwen/Qwen3-4B")),
            modelSource=source,  # type: ignore[arg-type]
            localModelPath=str(params.get("localModelPath") or "") or None,
            envName=env_name,
            pythonVersion=str(params.get("pythonVersion", "3.11")),
            port=_int_param(params.get("port"), 8013, 1024, 65535),
            maxModelLen=_int_param(params.get("maxModelLen"), 2048, 256, 65536),
            gpuMemoryUtilization=_float_param(params.get("gpuMemoryUtilization"), 0.75, 0.1, 0.95),
            prompt=str(params.get("prompt", "Return a compact JSON health response for this local Qwen3 deployment.")),
            dryRun=False,
            reuseExistingEnv=_bool_param(params.get("reuseExistingEnv"), True),
            installPackages=_csv_list(params.get("runtimePackages")),
            optimizationSteps=_int_param(params.get("optimizationSteps"), 3, 0, 5),
            benchmarkRequests=_int_param(params.get("benchmarkRequests"), 3, 1, 10),
        )
        try:
            try:
                response = self.autonomous_local_runtime.run(request, progress_callback=self.progress_callback)
            except TypeError as exc:
                if "progress_callback" not in str(exc):
                    raise
                response = self.autonomous_local_runtime.run(request)
            dumped = response.model_dump(mode="json")
            runtime_status = response.status
            simulated = response.status == "planned"
            outputs = {
                "blockId": input_.block.id,
                "adapterCall": call.model_dump(mode="json"),
                "contract": block_definition(input_.block.type).outputs,
                "skills": plan.skills,
                "simulated": simulated,
                "autonomousLocal": dumped,
                "retrievalMemoryUsed": input_.globalConstraints.get("retrievalMemory", []),
            }
            metrics: dict[str, str | int | float] = {
                "adapterSimulated": int(simulated),
                "requiresApproval": 0,
                "skillSelected": int(bool(call.skillId)),
                "runtimeStatus": runtime_status,
                "envName": request.envName,
                "runtimeWorkspace": response.workspace,
                "steps": len(response.steps),
                "optimizationSteps": len(response.optimizationResults),
                "plannedOptimizationSteps": request.optimizationSteps,
            }
            failed_step = next((step for step in response.steps if step.status == "error"), None)
            if failed_step:
                metrics["failedStep"] = failed_step.id
                if failed_step.stderrTail:
                    metrics["stderrTail"] = failed_step.stderrTail[-500:]
            hints = [f"Autonomous local deployment run {response.runId} finished with status {response.status}."]
            hints.extend(response.nextActions[:3])
            return outputs, metrics, hints
        except Exception as exc:  # noqa: BLE001 - preserve a typed BlockResult through the verifier.
            return (
                {
                    "blockId": input_.block.id,
                    "adapterCall": call.model_dump(mode="json"),
                    "contract": block_definition(input_.block.type).outputs,
                    "skills": plan.skills,
                    "simulated": False,
                    "autonomousLocal": {"status": "error", "message": str(exc)},
                    "retrievalMemoryUsed": input_.globalConstraints.get("retrievalMemory", []),
                },
                {
                    "adapterSimulated": 0,
                    "requiresApproval": 0,
                    "skillSelected": int(bool(call.skillId)),
                    "runtimeStatus": "error",
                    "runtimeError": str(exc),
                    "envName": request.envName,
                    "optimizationSteps": 0,
                },
                [str(exc)],
            )


class CriticVerifierAgent:
    def __init__(self, agent_model: AgentModelClient | None = None) -> None:
        self.agent_model = agent_model or AgentModelClient()

    def verify(self, input_: BlockInput, metrics: dict[str, str | int | float]) -> list[ErrorTrace]:
        if input_.block.type == "autonomous-local-deploy":
            if metrics.get("runtimeStatus") == "error":
                detail = str(metrics.get("runtimeError") or "The block-local deployment runtime returned an error status.")
                if failed_step := metrics.get("failedStep"):
                    detail = f"Failed step: {failed_step}. {detail}"
                if workspace := metrics.get("runtimeWorkspace"):
                    detail = f"{detail} Inspect workspace: {workspace}."
                if stderr_tail := metrics.get("stderrTail"):
                    detail = f"{detail} stderr tail: {stderr_tail}"
                return self._with_model_verdict(
                    input_,
                    metrics,
                    [
                        ErrorTrace(
                            id=f"err-{input_.block.id}",
                            code="AUTONOMOUS_LOCAL_DEPLOY_FAILED",
                            message="Autonomous local deployment runbook failed.",
                            detail=detail,
                            metrics=metrics,
                        )
                    ],
                )
            return self._with_model_verdict(input_, metrics, [])
        failure_block_id = str(input_.globalConstraints.get("failureBlockId", ""))
        attempt = input_.loopContext.attempt if input_.loopContext else 1
        if input_.block.id != failure_block_id or attempt > 1:
            return self._with_model_verdict(input_, metrics, [])
        if input_.block.type == "latency-benchmark":
            return self._with_model_verdict(input_, metrics, [ErrorTrace(id=f"err-{input_.block.id}", code="P95_MISS", message="p95 latency exceeded the target during replay.", detail="Simulated p95 latency missed the planned target with cache fragmentation.", metrics={"p95Ms": int(metrics.get("p95Ms", 442)), "attempt": attempt})])
        if input_.block.type == "throughput-benchmark":
            return self._with_model_verdict(input_, metrics, [ErrorTrace(id=f"err-{input_.block.id}", code="TPS_MISS", message="Throughput missed the target tokens per second.", detail="Simulated tokens/s remained below the planned throughput gate.", metrics={"targetTps": int(metrics.get("tps", 2400)), "attempt": attempt})])
        if input_.block.type == "health-check":
            return self._with_model_verdict(input_, metrics, [ErrorTrace(id=f"err-{input_.block.id}", code="HEALTH_TIMEOUT", message="Endpoint health check failed while loading the model.", detail="Simulated context length or runtime setting exceeded local capacity.", metrics={"attempt": attempt})])
        if input_.block.type == "quality-eval":
            return self._with_model_verdict(input_, metrics, [ErrorTrace(id=f"err-{input_.block.id}", code="QUALITY_REGRESSION", message="Quality regression detected under optimized serving candidate.", detail="Simulated quality score fell below the acceptance threshold.", metrics={"quality": 0.78, "attempt": attempt})])
        return self._with_model_verdict(input_, metrics, [ErrorTrace(id=f"err-{input_.block.id}", code="BLOCK_GATE_FAILED", message="Workflow block failed in simulated adapter.", detail="Planner marked this block as the primary failure branch.", metrics={"attempt": attempt})])

    def _with_model_verdict(self, input_: BlockInput, metrics: dict[str, str | int | float], errors: list[ErrorTrace]) -> list[ErrorTrace]:
        response = self.agent_model.chat_json(
            agent="critic",
            task="Review the block result. You may enrich existing errors but cannot execute tools.",
            payload={
                "blockInput": input_.model_dump(mode="json"),
                "metrics": metrics,
                "deterministicErrors": [error.model_dump(mode="json") for error in errors],
            },
            schema_hint={"verdict": "pass|fail", "message": "string", "detail": "string", "retryable": "boolean"},
            fallback={},
        )
        if not response:
            return errors
        if errors:
            if isinstance(response.get("message"), str) and response["message"].strip():
                errors[0].message = response["message"].strip()
            if isinstance(response.get("detail"), str) and response["detail"].strip():
                errors[0].detail = response["detail"].strip()
            if isinstance(response.get("retryable"), bool):
                errors[0].retryable = response["retryable"]
            errors[0].metrics["agentModelUsed"] = 1
            return errors
        if response.get("verdict") == "fail" and self.agent_model.settings.allow_critic_failures:
            return [
                ErrorTrace(
                    id=f"err-{input_.block.id}-model",
                    code="MODEL_CRITIC_FAIL",
                    message=str(response.get("message") or "Agent model critic rejected the block result."),
                    detail=str(response.get("detail") or "The model critic produced a fail verdict over simulated outputs."),
                    retryable=bool(response.get("retryable", True)),
                    metrics={"agentModelUsed": 1},
                )
            ]
        return []


class RepairAgent:
    def __init__(self, agent_model: AgentModelClient | None = None) -> None:
        self.agent_model = agent_model or AgentModelClient()

    def propose(self, input_: BlockInput, errors: list[ErrorTrace]) -> list[PlanPatch]:
        if not errors:
            return []
        reason = errors[0].message
        if input_.block.type == "latency-benchmark":
            after = {"maxModelLength": 16384, "kvCache": "prefix cache", "maxBatchedTokens": 4096}
        elif input_.block.type == "throughput-benchmark":
            after = {"maxBatchedTokens": 16384, "schedulerDelayMs": 6, "prefixCache": True}
        elif input_.block.type == "health-check":
            after = {"framework": "llama.cpp", "maxModelLength": 8192, "target": "local process"}
        elif input_.block.type == "quality-eval":
            after = {"quantization": "SmoothQuant int8", "engine": "rebuild", "rerun": "quality gate"}
        elif input_.block.type == "autonomous-local-deploy":
            params = _params_for(input_.block)
            package_items = _csv_list(params.get("runtimePackages"))
            if not any(item.replace(" ", "").startswith("transformers<5") for item in package_items):
                package_items.insert(1 if package_items else 0, "transformers<5")
            after = {
                "runtimePackages": ",".join(package_items),
                "reuseExistingEnv": True,
                "maxModelLen": min(_int_param(params.get("maxModelLen"), 2048, 256, 65536), 2048),
                "gpuMemoryUtilization": min(_float_param(params.get("gpuMemoryUtilization"), 0.75, 0.1, 0.95), 0.75),
            }
        else:
            after = {"retry": True, "strategy": input_.globalConstraints.get("retryStrategy", "retry with safer defaults")}
        patch = PlanPatch(
            id=f"repair-{input_.block.id}",
            scope="block",
            targetId=input_.block.id,
            operation="update",
            before=input_.block.params or {},
            after=after,
            reason=reason,
            requiresApproval=False,
        )
        response = self.agent_model.chat_json(
            agent="repair",
            task="Refine the repair patch for this failed block. Keep it scoped and safe.",
            payload={
                "blockInput": input_.model_dump(mode="json"),
                "errors": [error.model_dump(mode="json") for error in errors],
                "basePatch": patch.model_dump(mode="json"),
            },
            schema_hint={"after": "object", "reason": "string", "requiresApproval": "boolean"},
            fallback={},
        )
        if isinstance(response.get("after"), dict):
            patch.after = {**(patch.after if isinstance(patch.after, dict) else {}), **response["after"]}
        if isinstance(response.get("reason"), str) and response["reason"].strip():
            patch.reason = response["reason"].strip()
        if isinstance(response.get("requiresApproval"), bool):
            patch.requiresApproval = response["requiresApproval"]
        return [patch]


class ArtifactReporter:
    def __init__(self, agent_model: AgentModelClient | None = None) -> None:
        self.agent_model = agent_model or AgentModelClient()

    def report(self, input_: BlockInput, result_status: str, metrics: dict[str, str | int | float]) -> list[ArtifactRef]:
        definition = block_definition(input_.block.type)
        artifact_name = definition.outputs[0] if definition.outputs else "block result"
        model_response = self.agent_model.chat_json(
            agent="artifact_reporter",
            task="Create a concise artifact summary for this block result.",
            payload={"blockInput": input_.model_dump(mode="json"), "resultStatus": result_status, "metrics": metrics},
            schema_hint={"summary": "string", "artifactTags": ["string"]},
            fallback={},
        )
        return [
            ArtifactRef(
                id=f"artifact-{input_.runId}-{input_.block.id}",
                kind="report" if input_.block.type == "final-report" else "block-output",
                name=f"{input_.block.id} {artifact_name}",
                uri=f"memory://runs/{input_.runId}/blocks/{input_.block.id}",
                metadata={
                    "status": result_status,
                    "metrics": metrics,
                    "outputs": definition.outputs,
                    "agentModel": self.agent_model.metadata(used=bool(model_response)),
                    "modelSummary": model_response.get("summary") if isinstance(model_response, dict) else None,
                    "modelTags": _string_list(model_response.get("artifactTags")) if isinstance(model_response, dict) else [],
                },
            )
        ]


class BlockLocalAgentRuntime:
    """Owns all block-internal planning, worker, verifier, repair, and reporting."""

    def __init__(
        self,
        router: ToolAdapterRouter | None = None,
        agent_model: AgentModelClient | None = None,
        skill_registry: SkillRegistry | None = None,
        retrieval_service: OnlineRetrievalService | None = None,
        autonomous_local_runtime: AutonomousLocalDeploymentRuntime | None = None,
    ) -> None:
        self.agent_model = agent_model or AgentModelClient()
        self.skill_registry = skill_registry or SkillRegistry()
        self.retrieval_service = retrieval_service
        self.autonomous_local_runtime = autonomous_local_runtime
        self.block_planner = BlockPlannerAgent(self.agent_model, self.skill_registry)
        self.worker = WorkerAgent(router, self.agent_model, self.skill_registry, self.retrieval_service, self.autonomous_local_runtime)
        self.critic = CriticVerifierAgent(self.agent_model)
        self.repair = RepairAgent(self.agent_model)
        self.reporter = ArtifactReporter(self.agent_model)

    def set_progress_callback(self, callback: ProgressCallback | None) -> None:
        self.worker.progress_callback = callback

    def plan(self, block: WorkflowBlockSpec, planner_title: str, failure_strategy: str | None = None) -> BlockAgentPlan:
        return self.block_planner.plan(block, planner_title, failure_strategy)

    def execute(self, input_: BlockInput, planner_title: str) -> BlockResult:
        plan = self.plan(input_.block, planner_title, input_.globalConstraints.get("retryStrategy"))
        outputs, metrics, hints = self.worker.run(input_, plan)
        errors = self.critic.verify(input_, metrics)
        patches = self.repair.propose(input_, errors)
        status = "error" if errors else "complete"
        artifacts = self.reporter.report(input_, status, metrics)
        artifacts.extend(_artifact_refs_from_outputs(outputs))
        return BlockResult(
            blockId=input_.block.id,
            status=status,
            outputs=outputs if not errors else {"partial": outputs, "errorCode": errors[0].code},
            artifacts=artifacts,
            metrics=metrics,
            errors=errors,
            patches=patches,
            nextHints=hints + ([patch.reason for patch in patches] if patches else []),
        )
