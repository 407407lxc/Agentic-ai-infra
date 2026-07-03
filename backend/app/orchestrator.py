from __future__ import annotations

from collections import defaultdict, deque
from uuid import uuid4

from .block_runtime import BlockLocalAgentRuntime
from .event_bus import EventBus
from .llm_provider import agent_prompt_trace_sink
from .loop_controller import LoopPolicyController
from .models import (
    ArtifactRef,
    BlockInput,
    ErrorTrace,
    ExecutionEvent,
    GlobalRunState,
    LoopContext,
    PlanPatch,
    RunCreateRequest,
    RunCreateResponse,
    StageRuntime,
    WorkflowBlockSpec,
    WorkflowGraph,
    utc_now_iso,
)
from .presets import block_definition, edge_contracts
from .retrieval import OnlineRetrievalService
from .store import InMemoryStore, RunRecord, WorkflowRecord
from .validator import GraphValidator


IGNORED_SCHEDULER_EDGES = {"retry", "rollback", "error"}


class GlobalWorkflowOrchestrator:
    """Global control plane that schedules blocks and consumes BlockResult only."""

    def __init__(
        self,
        store: InMemoryStore,
        event_bus: EventBus,
        block_runtime: BlockLocalAgentRuntime | None = None,
        loop_controller: LoopPolicyController | None = None,
        validator: GraphValidator | None = None,
        retrieval_service: OnlineRetrievalService | None = None,
    ) -> None:
        self.store = store
        self.event_bus = event_bus
        self.block_runtime = block_runtime or BlockLocalAgentRuntime()
        self.loop_controller = loop_controller or LoopPolicyController()
        self.validator = validator or GraphValidator()
        self.retrieval_service = retrieval_service

    def register_workflow(self, planner, revision: str = "plan-rev-001") -> WorkflowRecord:
        record = WorkflowRecord(
            workflow_id=planner.id,
            planner=planner,
            graph=planner.graph,
            revision=revision,
            edge_contracts=edge_contracts(planner.graph),
        )
        return self.store.save_workflow(record)

    def create_run(self, request: RunCreateRequest) -> RunCreateResponse:
        run = self.create_run_record(request)
        self.run_to_completion(run)
        return self.run_response(run)

    def create_run_record(self, request: RunCreateRequest) -> RunRecord:
        workflow_id = request.workflowId or (request.planner.id if request.planner else None)
        if not workflow_id:
            workflow_id = f"wf-{uuid4().hex[:8]}"

        graph = request.graph
        report = self.validator.validate(graph)
        if not report.valid:
            raise ValueError("; ".join(issue.message for issue in report.issues if issue.severity == "error"))

        planner = request.planner
        if planner is None:
            workflow = self.store.get_workflow(workflow_id)
            if workflow is None:
                raise KeyError(f"Unknown workflow: {workflow_id}")
            planner = workflow.planner
        else:
            self.store.save_workflow(
                WorkflowRecord(
                    workflow_id=workflow_id,
                    planner=planner,
                    graph=graph,
                    revision="plan-rev-001",
                    edge_contracts=edge_contracts(graph),
                )
            )

        run_id = f"run-{workflow_id}-{uuid4().hex[:8]}"
        state = GlobalRunState(
            runId=run_id,
            workflowId=workflow_id,
            status="running",
            branchId=request.branchId,
            blockRuntime={block.id: StageRuntime(status="idle", attempt=0, lastMessage="Waiting") for block in graph.blocks},
        )
        run = RunRecord(run_id=run_id, workflow_id=workflow_id, planner=planner, graph=graph, state=state)
        self.store.save_run(run)
        return run

    def run_response(self, run: RunRecord) -> RunCreateResponse:
        return RunCreateResponse(
            id=run.run_id,
            runId=run.run_id,
            scenarioId=run.workflow_id,
            status=run.state.status,
            createdAt=utc_now_iso(),
            eventStreamUrl=f"/ws/workflows/runs/{run.run_id}/events",
        )

    def run_to_completion_by_id(self, run_id: str) -> None:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(f"Unknown run: {run_id}")
        try:
            self.run_to_completion(run)
        except Exception as exc:  # noqa: BLE001 - keep background failures observable in run state and events.
            run.state.status = "error"
            self.event_bus.publish(
                run.run_id,
                "global-orchestrator",
                "Global Orchestrator",
                "error",
                1,
                "Workflow background execution failed",
                str(exc),
            )

    def run_to_completion(self, run: RunRecord) -> None:
        for block in self._schedule(run.graph):
            self._execute_block(run, block)
            if run.state.status == "error":
                return
        run.state.status = "complete"

    def retry_block(self, run_id: str, block_id: str | None = None, retry_strategy: str | None = None) -> tuple[str, int, list[ExecutionEvent]]:
        run = self.store.get_run(run_id)
        if not run:
            raise KeyError(f"Unknown run: {run_id}")
        target_id = block_id or self._latest_error_block(run_id) or run.graph.failureBlockId
        block = next((item for item in run.graph.blocks if item.id == target_id), None)
        if block is None:
            raise KeyError(f"Unknown block: {target_id}")

        before = len(self.event_bus.list(run_id))
        policy = self.loop_controller.find_policy_for_block(run.graph, block.id)
        attempt = max(run.state.blockRuntime.get(block.id, StageRuntime(status="idle")).attempt + 1, 2)
        loop_context = LoopContext(loopId=policy.id if policy else "manual-retry", attempt=attempt, maxIterations=policy.maxIterations if policy else attempt)
        diff = retry_strategy or run.graph.retryStrategy
        self.event_bus.publish(run_id, block.id, self._label(block), "retry", attempt, "Manual retry requested", diff, loop_id=loop_context.loopId, diff=diff, metrics={"attempt": attempt})
        with agent_prompt_trace_sink(self._agent_trace_sink(run, block, attempt)):
            result = self._execute_runtime_with_progress(run, block, attempt, self._block_input(run, block, loop_context))
        self._commit_result(run, block, result, attempt)
        if result.status == "error":
            error = self._first_error(block, result, attempt)
            self.event_bus.publish(run_id, block.id, self._label(block), "error", attempt, error.message, error.detail, loop_id=loop_context.loopId, metrics=error.metrics or result.metrics)
            run.state.status = "error"
            return block.id, attempt, self.event_bus.list(run_id)[before:]
        self._publish_metric_if_needed(run, block, attempt, result.metrics, loop_context.loopId)
        self._publish_complete(run, block, attempt, "Manual retry completed in backend block-local runtime.", diff, loop_context.loopId)
        run.state.status = "complete"
        return block.id, attempt, self.event_bus.list(run_id)[before:]

    def _execute_block(self, run: RunRecord, block: WorkflowBlockSpec) -> None:
        attempt = 1
        stage = self._label(block)
        self._set_runtime(run, block.id, "running", attempt, f"{stage} started")
        self.event_bus.publish(run.run_id, block.id, stage, "stage-start", attempt, f"{stage} started", f"Global scheduler dispatched block {block.id} with typed upstream outputs.")
        agent_model = getattr(self.block_runtime, "agent_model", None)
        if agent_model is not None and agent_model.enabled:
            meta = agent_model.metadata(used=True)
            self.event_bus.publish(
                run.run_id,
                block.id,
                stage,
                "info",
                attempt,
                "Agent model provider active",
                f"{meta['provider']} model {meta['model']} is available to scoped block-local agents.",
                metrics={"agentModelEnabled": 1},
            )

        adapter = block.adapter or block_definition(block.type).adapter
        if adapter != "internal":
            self.event_bus.publish(run.run_id, block.id, stage, "api", attempt, f"{adapter} adapter boundary simulated", "Adapter router reserved the integration boundary without executing external side effects.", diff=f"{adapter} adapter -> simulated")

        if block.type == "human-approval":
            self.event_bus.publish(run.run_id, block.id, stage, "api", attempt, "Human approval gate recorded", "Runtime policy marks this gate as human-owned; external side effects remain approval-gated.", metrics={"requiresApproval": 1})

        with agent_prompt_trace_sink(self._agent_trace_sink(run, block, attempt)):
            result = self._execute_runtime_with_progress(run, block, attempt, self._block_input(run, block))
        loop_id: str | None = None
        previous_diffs: list[str] = []

        while result.status == "error":
            error = self._first_error(block, result, attempt)
            self._set_runtime(run, block.id, "error", attempt, error.message)
            self.event_bus.publish(run.run_id, block.id, stage, "error", attempt, error.message, error.detail, loop_id=loop_id, metrics=error.metrics or result.metrics)
            should_retry, policy = self.loop_controller.should_retry(run.graph, run.state, result)
            if not should_retry or not policy:
                diff = self._patch_diff(result.patches)
                self._commit_result(run, block, result, attempt)
                if policy:
                    exhausted = attempt >= policy.maxIterations
                    message = "Retry budget exhausted" if exhausted else "Retry stopped by loop policy"
                    detail = policy.failureCriteria if exhausted else "The verifier returned a non-retryable error or the loop policy declined another attempt."
                    self.event_bus.publish(run.run_id, block.id, stage, "error", attempt, message, detail, loop_id=policy.id, diff=diff, metrics={"attempt": attempt, "maxIterations": policy.maxIterations})
                run.state.status = "error"
                return
            diff = self._patch_diff(result.patches)
            if diff:
                previous_diffs.append(diff)
            self._apply_retry_patches(block, result.patches)
            loop_context = self.loop_controller.next_context(run.state, policy, previous_diffs)
            loop_id = policy.id
            self.event_bus.publish(run.run_id, block.id, stage, "retry", loop_context.attempt, "Retry accepted with workflow diff", run.graph.retryStrategy, loop_id=policy.id, diff=diff, metrics={"retryBudgetLeft": policy.maxIterations - loop_context.attempt, "attempt": loop_context.attempt})
            attempt = loop_context.attempt
            self._set_runtime(run, block.id, "running", attempt, f"{stage} retry attempt {attempt} started")
            with agent_prompt_trace_sink(self._agent_trace_sink(run, block, attempt)):
                result = self._execute_runtime_with_progress(run, block, attempt, self._block_input(run, block, loop_context))

        self._commit_result(run, block, result, attempt)
        self._publish_metric_if_needed(run, block, attempt, result.metrics, loop_id)
        if block.type == "final-report":
            self.event_bus.publish(run.run_id, block.id, stage, "api", attempt, "Artifact manifest published", "Reports, logs, scorecards, and replay bundle are available via artifact refs.", diff=f"GET /api/workflows/runs/{run.run_id}/artifacts")
        final_diff = previous_diffs[-1] if previous_diffs else None
        detail = "Retry passed the block gate and propagated updated parameters to downstream blocks." if attempt > 1 else f"{stage} complete"
        self._publish_complete(run, block, attempt, detail, final_diff, loop_id)

    def _block_input(self, run: RunRecord, block: WorkflowBlockSpec, loop_context: LoopContext | None = None) -> BlockInput:
        retrieval_memory = self.retrieval_service.compact_context_memory(workflow_id=run.workflow_id, run_id=run.run_id) if self.retrieval_service else []
        return BlockInput(
            workflowId=run.workflow_id,
            runId=run.run_id,
            block=block,
            upstreamOutputs=self._upstream_outputs(run.graph, run.state, block.id),
            artifacts=run.artifacts,
            globalConstraints={
                "failureBlockId": run.graph.failureBlockId,
                "retryStrategy": run.graph.retryStrategy,
                "expectedOutcome": run.graph.expectedOutcome,
                "retrievalMemory": retrieval_memory,
            },
            loopContext=loop_context,
        )

    def _execute_runtime_with_progress(self, run: RunRecord, block: WorkflowBlockSpec, attempt: int, input_: BlockInput):
        setter = getattr(self.block_runtime, "set_progress_callback", None)
        if callable(setter):
            setter(self._step_progress_sink(run, block, attempt))
        try:
            return self.block_runtime.execute(input_, run.planner.title)
        finally:
            if callable(setter):
                setter(None)

    def _commit_result(self, run: RunRecord, block: WorkflowBlockSpec, result, attempt: int) -> None:
        run.state.outputsByBlock[block.id] = result.outputs
        run.artifacts.extend(result.artifacts)
        last_message = result.nextHints[-1] if result.nextHints else result.status
        if result.status == "error" and result.errors:
            last_message = result.errors[0].message
        self._set_runtime(run, block.id, "complete" if result.status == "complete" else result.status, attempt, last_message)

    def _publish_complete(self, run: RunRecord, block: WorkflowBlockSpec, attempt: int, detail: str, diff: str | None, loop_id: str | None = None) -> None:
        stage = self._label(block)
        message = f"{stage} recovered" if attempt > 1 else f"{stage} complete"
        self.event_bus.publish(run.run_id, block.id, stage, "stage-complete", attempt, message, detail, loop_id=loop_id, diff=diff)

    def _publish_metric_if_needed(self, run: RunRecord, block: WorkflowBlockSpec, attempt: int, metrics: dict, loop_id: str | None = None) -> None:
        if "benchmark" in block.type or "eval" in block.type or "test" in block.type or block.type == "autonomous-local-deploy":
            self.event_bus.publish(run.run_id, block.id, self._label(block), "metric", attempt, "Metric snapshot captured", "Scorecard normalized latency, throughput, quality, and pass-rate signals.", loop_id=loop_id, metrics=metrics)

    def _set_runtime(self, run: RunRecord, block_id: str, status: str, attempt: int, message: str) -> None:
        run.state.blockRuntime[block_id] = StageRuntime(status=status, attempt=attempt, lastMessage=message)

    def _agent_trace_sink(self, run: RunRecord, block: WorkflowBlockSpec, attempt: int):
        stage = self._label(block)

        def sink(trace: dict) -> None:
            agent = str(trace.get("agent") or "agent")
            phase = str(trace.get("phase") or "trace")
            task = str(trace.get("task") or "")
            status = str(trace.get("status") or phase)
            self.event_bus.publish(
                run.run_id,
                block.id,
                stage,
                "agent-prompt",
                attempt,
                f"{agent} {phase}",
                task or f"{agent} prompt trace",
                metrics={"agentPromptTrace": 1, "status": status},
                trace=trace,
            )

        return sink

    def _step_progress_sink(self, run: RunRecord, block: WorkflowBlockSpec, attempt: int):
        stage = self._label(block)

        def sink(progress: dict) -> None:
            kind = str(progress.get("kind") or "step-progress")
            if kind not in {"step-start", "step-progress", "step-complete"}:
                kind = "step-progress"
            metrics = progress.get("metrics") if isinstance(progress.get("metrics"), dict) else {}
            message = str(progress.get("message") or metrics.get("stepTitle") or "子步骤进度更新")
            detail = str(progress.get("detail") or "")
            self.event_bus.publish(
                run.run_id,
                block.id,
                stage,
                kind,  # type: ignore[arg-type]
                attempt,
                message,
                detail,
                metrics={key: value for key, value in metrics.items() if isinstance(value, (str, int, float))},
            )
            if isinstance(metrics.get("progressPct"), (int, float)):
                self._set_runtime(run, block.id, "running", attempt, message)

        return sink

    def _first_error(self, block: WorkflowBlockSpec, result, attempt: int) -> ErrorTrace:
        if result.errors:
            return result.errors[0]
        return ErrorTrace(
            id=f"err-{block.id}-unknown",
            code="BLOCK_ERROR",
            message=f"{self._label(block)} failed verification.",
            detail="BlockResult.status was error but no ErrorTrace was attached.",
            metrics={"attempt": attempt},
        )

    def _schedule(self, graph: WorkflowGraph) -> list[WorkflowBlockSpec]:
        blocks = {block.id: block for block in graph.blocks}
        indegree = {block.id: 0 for block in graph.blocks}
        outgoing: dict[str, list[str]] = defaultdict(list)
        for item in graph.edges:
            if item.kind in IGNORED_SCHEDULER_EDGES:
                continue
            if item.source in blocks and item.target in blocks:
                outgoing[item.source].append(item.target)
                indegree[item.target] += 1
        ready = deque(sorted([block_id for block_id, degree in indegree.items() if degree == 0], key=lambda item: (blocks[item].position.x, blocks[item].position.y)))
        ordered: list[WorkflowBlockSpec] = []
        while ready:
            block_id = ready.popleft()
            ordered.append(blocks[block_id])
            for target in sorted(outgoing[block_id], key=lambda item: (blocks[item].position.x, blocks[item].position.y)):
                indegree[target] -= 1
                if indegree[target] == 0:
                    ready.append(target)
        if len(ordered) != len(blocks):
            scheduled = {block.id for block in ordered}
            ordered.extend(sorted([block for block in graph.blocks if block.id not in scheduled], key=lambda item: (item.position.x, item.position.y)))
        return ordered

    def _upstream_outputs(self, graph: WorkflowGraph, state: GlobalRunState, block_id: str) -> dict:
        upstream: dict[str, dict] = {}
        for item in graph.edges:
            if item.target == block_id and item.source in state.outputsByBlock:
                upstream[item.source] = state.outputsByBlock[item.source]
        return upstream

    def _label(self, block: WorkflowBlockSpec) -> str:
        return block.label or block_definition(block.type).label

    def _patch_diff(self, patches: list[PlanPatch]) -> str:
        return "; ".join(f"{patch.targetId}: {patch.before} -> {patch.after}" for patch in patches)

    def _apply_retry_patches(self, block: WorkflowBlockSpec, patches: list[PlanPatch]) -> None:
        for patch in patches:
            if patch.scope != "block" or patch.operation != "update" or patch.targetId != block.id:
                continue
            if not isinstance(patch.after, dict):
                continue
            block.params = {**(block.params or {}), **patch.after}

    def _latest_error_block(self, run_id: str) -> str | None:
        for event in reversed(self.event_bus.list(run_id)):
            if event.kind == "error":
                return event.stageId
        return None
