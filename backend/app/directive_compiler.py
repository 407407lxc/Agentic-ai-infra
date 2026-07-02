from __future__ import annotations

import re

from .llm_provider import AgentModelClient
from .models import DirectiveCompileRequest, DirectiveCompileResponse, PlanPatch, WorkflowGraph


APPROVAL_TERMS = ["public", "0.0.0.0", "kubernetes", "delete", "destructive", "production", "paid", "cost"]


class DirectiveCompilerAgent:
    """Compiles scoped natural-language directives into structured PlanPatch objects."""

    def __init__(self, agent_model: AgentModelClient | None = None) -> None:
        self.agent_model = agent_model or AgentModelClient()

    def compile(self, workflow_id: str, graph: WorkflowGraph, request: DirectiveCompileRequest) -> DirectiveCompileResponse:
        text = request.text.strip()
        target_id = request.targetId or workflow_id
        scope = "loop" if request.scope == "loop" else request.scope
        lowered = text.lower()
        requires_approval = any(term in lowered for term in APPROVAL_TERMS)
        patches: list[PlanPatch] = []
        reasoning = [
            "Parsed directive into a scoped patch request.",
            "Checked high-risk external side-effect terms.",
        ]

        if scope == "loop":
            loop = next((item for item in graph.loops if item.id == target_id), None)
            if loop:
                for frozen in loop.frozenParams:
                    if frozen.lower() in lowered:
                        requires_approval = True
                        reasoning.append(f"Directive touches frozen loop param: {frozen}.")
                max_iter = self._extract_iteration_count(text)
                if max_iter is not None:
                    patches.append(
                        PlanPatch(
                            id=f"patch-{target_id}-max-iterations",
                            scope="loop",
                            targetId=target_id,
                            operation="update",
                            before=loop.maxIterations,
                            after=max_iter,
                            reason="Directive requested a loop iteration budget change.",
                            requiresApproval=requires_approval,
                        )
                    )

        if not patches:
            after: dict[str, str | bool] = {"directive": text, "requiresReplan": True}
            if "local" in lowered or "127.0.0.1" in lowered:
                after["networkExposure"] = "local-only"
            if "docker" in lowered and ("avoid" in lowered or "no " in lowered or "do not" in lowered):
                after["forbid"] = "Docker"
            patches.append(
                PlanPatch(
                    id=f"patch-{target_id}-directive",
                    scope=scope,
                    targetId=target_id,
                    operation="update",
                    before=None,
                    after=after,
                    reason="Directive requires affected local plan to be regenerated before the next run.",
                    requiresApproval=requires_approval,
                )
            )

        diff_preview = [f"{patch.scope}:{patch.targetId} {patch.operation} -> {patch.after}" for patch in patches]
        model_response = self.agent_model.chat_json(
            agent="directive_compiler",
            task="Review a natural-language directive and enrich patch reasoning. Do not emit unsafe executable instructions.",
            payload={
                "workflowId": workflow_id,
                "request": request.model_dump(mode="json"),
                "graphLoops": [loop.model_dump(mode="json") for loop in graph.loops],
                "basePatches": [patch.model_dump(mode="json") for patch in patches],
            },
            schema_hint={"reasoningTrace": ["string"], "diffPreview": ["string"], "requiresApproval": "boolean"},
            fallback={},
        )
        if model_response:
            reasoning.extend(f"Agent model: {item}" for item in _string_list(model_response.get("reasoningTrace"))[:6])
            model_diff = _string_list(model_response.get("diffPreview"))
            if model_diff:
                diff_preview = model_diff[:8]
            if isinstance(model_response.get("requiresApproval"), bool):
                requires_approval = requires_approval or model_response["requiresApproval"]
                for patch in patches:
                    patch.requiresApproval = patch.requiresApproval or model_response["requiresApproval"]
            reasoning.append(f"Agent model provider: {self.agent_model.settings.provider}/{self.agent_model.settings.model}")
        return DirectiveCompileResponse(
            workflowId=workflow_id,
            directiveId=f"directive-{abs(hash((workflow_id, target_id, text))) % 1_000_000}",
            patches=patches,
            requiresApproval=any(patch.requiresApproval for patch in patches),
            diffPreview=diff_preview,
            reasoningTrace=reasoning,
        )

    def _extract_iteration_count(self, text: str) -> int | None:
        match = re.search(r"(\d+)\s*(?:iterations?|tries|retries|attempts?)", text, re.IGNORECASE)
        if match:
            return max(1, int(match.group(1)))
        match = re.search(r"max(?:imum)?\s*(\d+)", text, re.IGNORECASE)
        if match:
            return max(1, int(match.group(1)))
        return None


def _string_list(value) -> list[str]:
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]
