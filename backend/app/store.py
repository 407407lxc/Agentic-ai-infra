from __future__ import annotations

from dataclasses import dataclass, field

from .models import ArtifactRef, EdgeDataContract, GlobalRunState, PlanPatch, PlannerResult, WorkflowGraph


@dataclass
class WorkflowRecord:
    workflow_id: str
    planner: PlannerResult
    graph: WorkflowGraph
    revision: str
    edge_contracts: list[EdgeDataContract] = field(default_factory=list)
    patches: list[PlanPatch] = field(default_factory=list)


@dataclass
class RunRecord:
    run_id: str
    workflow_id: str
    planner: PlannerResult
    graph: WorkflowGraph
    state: GlobalRunState
    artifacts: list[ArtifactRef] = field(default_factory=list)


class InMemoryStore:
    def __init__(self) -> None:
        self.workflows: dict[str, WorkflowRecord] = {}
        self.runs: dict[str, RunRecord] = {}

    def save_workflow(self, record: WorkflowRecord) -> WorkflowRecord:
        self.workflows[record.workflow_id] = record
        return record

    def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        return self.workflows.get(workflow_id)

    def save_run(self, record: RunRecord) -> RunRecord:
        self.runs[record.run_id] = record
        return record

    def get_run(self, run_id: str) -> RunRecord | None:
        return self.runs.get(run_id)

    def clear(self) -> None:
        self.workflows.clear()
        self.runs.clear()

