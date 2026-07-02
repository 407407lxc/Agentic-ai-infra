from __future__ import annotations

from .models import AdapterCall, WorkflowAdapter
from .skills import SkillRegistry


SIMULATED_BY_DEFAULT = {"shell", "python", "kubernetes"}
SIDE_EFFECT_ACTIONS = {"download", "deploy", "start", "convert", "write", "publish", "allocate", "release"}


class ToolAdapterRouter:
    """Routes block-local worker calls to safe deterministic adapters."""

    def __init__(self, skill_registry: SkillRegistry | None = None) -> None:
        self.skill_registry = skill_registry or SkillRegistry()

    def route(
        self,
        *,
        adapter: WorkflowAdapter,
        action: str,
        params: dict,
        block_id: str,
        skill_id: str | None = None,
    ) -> AdapterCall:
        skill = self.skill_registry.get(skill_id) if skill_id else None
        lowered = action.lower()
        is_side_effect = any(token in lowered for token in SIDE_EFFECT_ACTIONS)
        skill_requires_approval = bool(skill and skill.safety.requiresApproval)
        skill_simulated = bool(skill and skill.safety.simulatedByDefault)
        adapter_allowed = not skill or adapter in skill.adapters
        requires_approval = adapter in SIMULATED_BY_DEFAULT or is_side_effect or skill_requires_approval or not adapter_allowed
        simulated = adapter in SIMULATED_BY_DEFAULT or adapter in {"internal", "rest", "websocket"} or skill_simulated
        skill_summary = f" using skill {skill.id}" if skill else ""
        return AdapterCall(
            id=f"adapter-{block_id}-{action.replace(' ', '-').lower()}",
            adapter=adapter,
            action=action,
            simulated=simulated,
            requiresApproval=requires_approval,
            skillId=skill.id if skill else None,
            skillName=skill.name if skill else None,
            summary=f"{adapter} adapter simulated {action}{skill_summary}; no external side effects were executed.",
            request={
                "params": params,
                "blockId": block_id,
                "skillId": skill.id if skill else None,
                "skillSafety": skill.safety.model_dump(mode="json") if skill else None,
            },
            response={
                "ok": adapter_allowed,
                "simulated": simulated,
                "requiresApproval": requires_approval,
                "adapterAllowedBySkill": adapter_allowed,
            },
        )
