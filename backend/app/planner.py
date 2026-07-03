from __future__ import annotations

from .llm_provider import AgentModelClient
from .models import PlanWorkflowRequest, PlanWorkflowResponse
from .presets import build_planner_result, edge_contracts
from .validator import GraphValidator


class GlobalPlannerAgent:
    """Phase-one planner that emits validated workflow topology and typed contracts."""

    def __init__(self, validator: GraphValidator | None = None, agent_model: AgentModelClient | None = None) -> None:
        self.validator = validator or GraphValidator()
        self.agent_model = agent_model or AgentModelClient()

    def plan(self, request: PlanWorkflowRequest) -> PlanWorkflowResponse:
        planner_intent = self._compile_planner_intent(request)
        if not planner_intent and request.forcedCaseId is None and self.agent_model.enabled:
            detail = self.agent_model.last_error or "planner agent returned an empty intent"
            raise ValueError(f"Planner agent failed for free-form goal: {detail}")
        planner = build_planner_result(request.prompt, request.forcedCaseId, planner_intent)
        report = self.validator.validate(planner.graph)
        reasoning = []
        if planner_intent:
            reasoning.append("Planner agent compiled the user goal into a structured workflow case and executable block params.")
        else:
            reasoning.append("Planner agent did not provide structured intent; deterministic template fallback selected the workflow case.")
        reasoning.extend(
            [
                "Generated Level 0 workflow graph with semantic block topology.",
                "Attached WorkflowLoopPolicy objects as first-class control policies.",
                "Compiled typed edge contracts from source outputs and target inputs.",
                "Validated graph topology and loop policy constraints.",
            ]
        )
        if not report.valid:
            errors = "; ".join(issue.message for issue in report.issues if issue.severity == "error")
            raise ValueError(errors)
        if report.issues:
            reasoning.extend(f"Validator warning: {issue.message}" for issue in report.issues)

        model_response = self.agent_model.chat_json(
            agent="global_planner",
            task="Review and enrich a validated workflow plan. Do not replace graph topology.",
            payload={
                "request": request.model_dump(mode="json"),
                "planner": planner.model_dump(mode="json"),
                "edgeContracts": [contract.model_dump(mode="json") for contract in edge_contracts(planner.graph)],
                "boundary": "Global planner owns topology and typed contracts only; block-local runtime owns internal commands.",
            },
            schema_hint={"summary": ["string"], "recommendations": ["string"], "risks": ["string"], "reasoningTrace": ["string"]},
            fallback={},
        )
        if model_response:
            if summary := self._string_list(model_response.get("summary")):
                planner.summary = summary[:8]
            if recommendations := self._string_list(model_response.get("recommendations")):
                planner.recommendations = recommendations[:8]
            if risks := self._string_list(model_response.get("risks")):
                planner.risks = risks[:8]
            if trace := self._string_list(model_response.get("reasoningTrace")):
                reasoning.extend(f"Agent model: {item}" for item in trace[:6])
            reasoning.append(f"Agent model provider: {self.agent_model.settings.provider}/{self.agent_model.settings.model}")

        return PlanWorkflowResponse(
            workflowId=planner.id,
            planner=planner,
            graph=planner.graph,
            loops=planner.graph.loops,
            reasoningTrace=reasoning,
            revision="plan-rev-001",
            edgeContracts=edge_contracts(planner.graph),
        )

    def _compile_planner_intent(self, request: PlanWorkflowRequest) -> dict:
        response = self.agent_model.chat_json(
            agent="global_planner",
            task=(
                "Compile the user's goal into a workflow case and executable block parameters. "
                "Extract explicit user requirements such as model id, conda environment name, local model path, "
                "benchmark count, optimization count, runtime, and endpoint preferences."
            ),
            payload={
                "request": request.model_dump(mode="json"),
                "availableCaseIds": [
                    "local-7b-low-vram",
                    "vllm-throughput",
                    "qwen3-4b-autonomous-local",
                    "qwen2.5-0.5b-autonomous-local",
                    "llamacpp-gguf-fallback",
                    "tensorrt-rollback",
                    "terminal-bench-harbor",
                ],
                "rules": [
                    "Choose qwen2.5-0.5b-autonomous-local for Qwen2.5-0.5B-Instruct local vLLM deployment goals.",
                    "If the user names a conda environment, put it in autonomousLocal.envName and set autonomousLocal.isolateEnvPerRun to false.",
                    "Do not invent destructive actions. Return only JSON.",
                ],
            },
            schema_hint={
                "caseId": "one availableCaseIds value",
                "confidence": "number from 0 to 1",
                "autonomousLocal": {
                    "modelId": "string",
                    "modelSource": "huggingface|modelscope|local",
                    "localModelPath": "string",
                    "envName": "string",
                    "isolateEnvPerRun": "boolean",
                    "pythonVersion": "3.10|3.11|3.12",
                    "port": "integer",
                    "maxModelLen": "integer",
                    "gpuMemoryUtilization": "number",
                    "runtimePackages": "comma-separated string",
                    "prompt": "string",
                    "reuseExistingEnv": "boolean",
                    "optimizationSteps": "integer",
                    "benchmarkRequests": "integer",
                },
                "reasoningTrace": ["string"],
            },
            fallback={},
            max_tokens=700,
        )
        return response if isinstance(response, dict) and response else {}

    def _string_list(self, value) -> list[str]:
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        if not isinstance(value, list):
            return []
        return [str(item) for item in value if isinstance(item, str) and item.strip()]
