from __future__ import annotations

from .models import ValidationIssue, ValidationReport, WorkflowGraph
from .presets import WORKFLOW_BLOCK_DEFINITIONS


class GraphValidator:
    """Validates global workflow topology and policies before a run starts."""

    def validate(self, graph: WorkflowGraph) -> ValidationReport:
        issues: list[ValidationIssue] = []
        block_ids = {block.id for block in graph.blocks}

        if not graph.blocks:
            issues.append(ValidationIssue(severity="error", message="Workflow graph must contain at least one block."))

        for block in graph.blocks:
            if block.type not in WORKFLOW_BLOCK_DEFINITIONS:
                issues.append(ValidationIssue(severity="error", message=f"Unknown block type: {block.type}", targetId=block.id))

        for edge in graph.edges:
            if edge.source not in block_ids:
                issues.append(ValidationIssue(severity="error", message=f"Edge source does not exist: {edge.source}", targetId=edge.id))
            if edge.target not in block_ids:
                issues.append(ValidationIssue(severity="error", message=f"Edge target does not exist: {edge.target}", targetId=edge.id))
            if edge.source == edge.target:
                issues.append(ValidationIssue(severity="warning", message="Self-referential edge is ignored by the scheduler.", targetId=edge.id))
            if edge.kind in {"retry", "rollback"} and not edge.target:
                issues.append(ValidationIssue(severity="error", message="Retry/rollback edge must have a concrete target.", targetId=edge.id))

        for loop in graph.loops:
            missing = [block_id for block_id in loop.includedBlockIds if block_id not in block_ids]
            if loop.entryBlockId not in block_ids:
                issues.append(ValidationIssue(severity="error", message=f"Loop entry block does not exist: {loop.entryBlockId}", targetId=loop.id))
            if loop.exitBlockId not in block_ids:
                issues.append(ValidationIssue(severity="error", message=f"Loop exit block does not exist: {loop.exitBlockId}", targetId=loop.id))
            if missing:
                issues.append(ValidationIssue(severity="error", message=f"Loop references missing blocks: {', '.join(missing)}", targetId=loop.id))
            if loop.maxIterations <= 0:
                issues.append(ValidationIssue(severity="error", message="Loop maxIterations must be greater than zero.", targetId=loop.id))
            if not loop.exitCriteria.strip():
                issues.append(ValidationIssue(severity="error", message="Loop exitCriteria is required.", targetId=loop.id))
            if not loop.failureCriteria.strip():
                issues.append(ValidationIssue(severity="error", message="Loop failureCriteria is required.", targetId=loop.id))
            overlap = sorted(set(loop.agentEditableParams).intersection(loop.frozenParams))
            if overlap:
                issues.append(ValidationIssue(severity="error", message=f"Loop params cannot be both editable and frozen: {', '.join(overlap)}", targetId=loop.id))

        if graph.failureBlockId not in block_ids:
            issues.append(ValidationIssue(severity="error", message=f"failureBlockId does not exist: {graph.failureBlockId}", targetId=graph.failureBlockId))

        return ValidationReport(valid=not any(issue.severity == "error" for issue in issues), issues=issues)

