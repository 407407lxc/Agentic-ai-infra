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
        planner = build_planner_result(request.prompt, request.forcedCaseId)
        report = self.validator.validate(planner.graph)
        reasoning = [
            "Selected deterministic planner case from prompt keywords.",
            "Generated Level 0 workflow graph with semantic block topology.",
            "Attached WorkflowLoopPolicy objects as first-class control policies.",
            "Compiled typed edge contracts from source outputs and target inputs.",
            "Validated graph topology and loop policy constraints.",
        ]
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

    def _string_list(self, value) -> list[str]:
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        if not isinstance(value, list):
            return []
        return [str(item) for item in value if isinstance(item, str) and item.strip()]
