from __future__ import annotations

from .models import BlockResult, GlobalRunState, LoopContext, WorkflowGraph, WorkflowLoopPolicy


class LoopPolicyController:
    """Applies global loop policy to structured BlockResult objects."""

    def find_policy_for_block(self, graph: WorkflowGraph, block_id: str) -> WorkflowLoopPolicy | None:
        candidates = [policy for policy in graph.loops if block_id in policy.includedBlockIds]
        if not candidates:
            return None
        return sorted(candidates, key=lambda item: len(item.includedBlockIds))[0]

    def current_attempt(self, state: GlobalRunState, policy: WorkflowLoopPolicy | None) -> int:
        if not policy:
            return 1
        return max(state.loopAttempts.get(policy.id, 1), 1)

    def should_retry(self, graph: WorkflowGraph, state: GlobalRunState, result: BlockResult) -> tuple[bool, WorkflowLoopPolicy | None]:
        if result.status != "error":
            return False, None
        policy = self.find_policy_for_block(graph, result.blockId)
        if not policy:
            return False, None
        errors = getattr(result, "errors", [])
        if errors and not any(error.retryable for error in errors):
            return False, policy
        current = self.current_attempt(state, policy)
        return current < policy.maxIterations, policy

    def next_context(self, state: GlobalRunState, policy: WorkflowLoopPolicy, previous_diffs: list[str]) -> LoopContext:
        next_attempt = self.current_attempt(state, policy) + 1
        state.loopAttempts[policy.id] = next_attempt
        return LoopContext(loopId=policy.id, attempt=next_attempt, maxIterations=policy.maxIterations, previousDiffs=previous_diffs)
