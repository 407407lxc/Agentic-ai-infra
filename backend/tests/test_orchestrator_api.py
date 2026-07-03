from fastapi.testclient import TestClient

from app.event_bus import EventBus
from app.main import app, event_bus, orchestrator, retrieval_service, store
from app.models import BlockInput, BlockResult, ErrorTrace, PlanPatch, PlanWorkflowRequest, RetrievalKeyInstruction, RetrievalResponse, RetrievalSource, RunCreateRequest
from app.orchestrator import GlobalWorkflowOrchestrator
from app.planner import GlobalPlannerAgent
from app.store import InMemoryStore


def setup_function():
    store.clear()
    event_bus.clear()
    retrieval_service.clear()


def test_orchestrator_runs_graph_with_retry_events_and_artifacts(monkeypatch):
    monkeypatch.setattr(
        retrieval_service,
        "retrieve",
        lambda request: RetrievalResponse(
            query=request.query,
            mode="search",
            online=True,
            sources=[
                RetrievalSource(
                    url="https://docs.vllm.ai/en/latest/getting_started/installation.html",
                    title="vLLM Installation",
                    snippet="Install vLLM from current docs.",
                    sourceType="fetched-page",
                    downloadedBytes=1024,
                )
            ],
            keyInstructions=[
                RetrievalKeyInstruction(
                    text="pip install vllm",
                    sourceUrl="https://docs.vllm.ai/en/latest/getting_started/installation.html",
                    kind="install",
                    confidence=0.9,
                )
            ],
        ),
    )
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="throughput vllm", forcedCaseId="vllm-throughput"))
    orchestrator.register_workflow(planned.planner)

    run = orchestrator.create_run(RunCreateRequest(workflowId=planned.workflowId, planner=planned.planner, graph=planned.graph, branchId="main"))
    events = event_bus.list(run.runId)
    artifact_response = store.get_run(run.runId)

    assert run.status == "complete"
    assert any(event.kind == "error" for event in events)
    assert any(event.kind == "retry" for event in events)
    assert any(event.kind == "stage-complete" and event.attempt >= 2 for event in events)
    assert artifact_response is not None
    assert artifact_response.artifacts


def test_api_plan_block_run_event_stream_and_artifact_schema():
    client = TestClient(app)

    plan_response = client.post("/api/workflows/plan", json={"prompt": "cpu gguf llama.cpp", "forcedCaseId": "llamacpp-gguf-fallback"})
    assert plan_response.status_code == 200
    payload = plan_response.json()
    assert payload["agentTraces"]
    planner_trace = payload["agentTraces"][0]
    assert planner_trace["agent"] == "global_planner"
    assert {message["role"] for message in planner_trace["messages"]} >= {"system", "user"}
    workflow_id = payload["workflowId"]
    failure_block_id = payload["graph"]["failureBlockId"]

    block_plan = client.get(f"/api/workflows/{workflow_id}/blocks/{failure_block_id}/plan")
    assert block_plan.status_code == 200
    assert block_plan.json()["steps"]

    run_response = client.post(
        "/api/workflows/runs",
        json={"workflowId": workflow_id, "planner": payload["planner"], "graph": payload["graph"], "branchId": "main", "adapterMode": "local"},
    )
    assert run_response.status_code == 200
    run_id = run_response.json()["runId"]

    with client.websocket_connect(f"/ws/workflows/runs/{run_id}/events") as websocket:
        first_event = websocket.receive_json()

    assert first_event["runId"] == run_id
    assert first_event["kind"] in {"stage-start", "api", "metric", "error", "retry", "stage-complete"}
    assert first_event["stageId"]

    run_summary = client.get(f"/api/workflows/runs/{run_id}")
    assert run_summary.status_code == 200
    assert run_summary.json()["status"] in {"running", "complete", "error", "stopped"}

    artifacts = client.get(f"/api/workflows/runs/{run_id}/artifacts")
    assert artifacts.status_code == 200
    assert artifacts.json()["artifacts"]


def test_api_rejects_freeform_plan_when_planner_agent_is_disabled():
    client = TestClient(app)

    response = client.post("/api/workflows/plan", json={"prompt": "创建名为test1的conda环境并部署Qwen2.5-0.5B-Instruct"})

    assert response.status_code == 422
    assert "Planner agent model is disabled" in response.json()["detail"]


class FailingUntilAttemptRuntime:
    agent_model = None

    def __init__(self, pass_on_attempt: int) -> None:
        self.pass_on_attempt = pass_on_attempt
        self.attempts_by_block: dict[str, list[int]] = {}

    def execute(self, input_: BlockInput, planner_title: str) -> BlockResult:
        attempt = input_.loopContext.attempt if input_.loopContext else 1
        self.attempts_by_block.setdefault(input_.block.id, []).append(attempt)
        if input_.block.id == input_.globalConstraints["failureBlockId"] and attempt < self.pass_on_attempt:
            return BlockResult(
                blockId=input_.block.id,
                status="error",
                outputs={"attempt": attempt},
                artifacts=[],
                metrics={"attempt": attempt},
                errors=[
                    ErrorTrace(
                        id=f"err-{input_.block.id}-{attempt}",
                        code="FORCED_VERIFY_FAIL",
                        message=f"Verifier failed attempt {attempt}",
                        detail="Forced test failure from block-local verifier.",
                        metrics={"attempt": attempt},
                    )
                ],
                patches=[],
                nextHints=[f"retry attempt {attempt}"],
            )
        return BlockResult(
            blockId=input_.block.id,
            status="complete",
            outputs={"attempt": attempt, "plannerTitle": planner_title},
            artifacts=[],
            metrics={"attempt": attempt},
            errors=[],
            patches=[],
            nextHints=[f"complete attempt {attempt}"],
        )


class PatchAwareRuntime:
    agent_model = None

    def __init__(self) -> None:
        self.params_by_block: dict[str, list[dict]] = {}

    def execute(self, input_: BlockInput, planner_title: str) -> BlockResult:
        attempt = input_.loopContext.attempt if input_.loopContext else 1
        self.params_by_block.setdefault(input_.block.id, []).append(dict(input_.block.params or {}))
        if input_.block.id == "autonomous-local-deploy" and attempt == 1:
            return BlockResult(
                blockId=input_.block.id,
                status="error",
                outputs={"attempt": attempt},
                artifacts=[],
                metrics={"attempt": attempt},
                errors=[
                    ErrorTrace(
                        id=f"err-{input_.block.id}-{attempt}",
                        code="FORCED_PATCH_FAIL",
                        message="Verifier failed before package repair.",
                        detail="Forced test failure requiring a scoped block patch.",
                        metrics={"attempt": attempt},
                    )
                ],
                patches=[
                    PlanPatch(
                        id="repair-runtime-packages",
                        scope="block",
                        targetId=input_.block.id,
                        operation="update",
                        before=input_.block.params or {},
                        after={"runtimePackages": "vllm==0.11.0,transformers<5"},
                        reason="Pin transformers below 5 for vLLM tokenizer compatibility.",
                    )
                ],
                nextHints=["retry with pinned transformers"],
            )
        return BlockResult(
            blockId=input_.block.id,
            status="complete",
            outputs={"attempt": attempt, "plannerTitle": planner_title},
            artifacts=[],
            metrics={"attempt": attempt},
            errors=[],
            patches=[],
            nextHints=["patch applied"],
        )


class ProgressRuntime:
    agent_model = None

    def __init__(self) -> None:
        self.progress_callback = None

    def set_progress_callback(self, callback):
        self.progress_callback = callback

    def execute(self, input_: BlockInput, planner_title: str) -> BlockResult:
        if self.progress_callback:
            self.progress_callback(
                {
                    "kind": "step-progress",
                    "message": "安装依赖进行中",
                    "detail": "uv cache changed",
                    "metrics": {
                        "stepId": "install-runtime-packages",
                        "stepTitle": "Install runtime packages",
                        "stepIndex": 1,
                        "stepTotal": 3,
                        "stepProgressPct": 40,
                        "progressPct": 20,
                        "bytesChanged": 1024,
                    },
                }
            )
        return BlockResult(
            blockId=input_.block.id,
            status="complete",
            outputs={"plannerTitle": planner_title},
            artifacts=[],
            metrics={"ok": 1},
            errors=[],
            patches=[],
            nextHints=["done"],
        )


def test_orchestrator_publishes_block_substep_progress_events():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="throughput vllm", forcedCaseId="vllm-throughput"))
    runtime = ProgressRuntime()
    bus = EventBus()
    local_store = InMemoryStore()
    local_orchestrator = GlobalWorkflowOrchestrator(local_store, bus, block_runtime=runtime)

    run = local_orchestrator.create_run(RunCreateRequest(workflowId=planned.workflowId, planner=planned.planner, graph=planned.graph))
    events = bus.list(run.runId)

    assert run.status == "complete"
    progress_event = next(event for event in events if event.kind == "step-progress")
    assert progress_event.metrics["stepId"] == "install-runtime-packages"
    assert progress_event.metrics["progressPct"] == 20


def test_orchestrator_applies_repair_patch_before_retry():
    planned = GlobalPlannerAgent().plan(
        PlanWorkflowRequest(prompt="从零开始部署 Qwen/Qwen2.5-0.5B-Instruct 本地 vLLM 推理，benchmark，并进行 3 step 优化")
    )
    runtime = PatchAwareRuntime()
    bus = EventBus()
    local_store = InMemoryStore()
    local_orchestrator = GlobalWorkflowOrchestrator(local_store, bus, block_runtime=runtime)

    run = local_orchestrator.create_run(RunCreateRequest(workflowId=planned.workflowId, planner=planned.planner, graph=planned.graph))

    assert run.status == "complete"
    assert "transformers<5" in runtime.params_by_block["autonomous-local-deploy"][1]["runtimePackages"]
    assert any(event.stageId == "autonomous-local-deploy" and event.kind == "retry" for event in bus.list(run.runId))


def test_orchestrator_retries_until_later_attempt_passes():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="throughput vllm", forcedCaseId="vllm-throughput"))
    runtime = FailingUntilAttemptRuntime(pass_on_attempt=4)
    bus = EventBus()
    local_store = InMemoryStore()
    local_orchestrator = GlobalWorkflowOrchestrator(local_store, bus, block_runtime=runtime)

    run = local_orchestrator.create_run(RunCreateRequest(workflowId=planned.workflowId, planner=planned.planner, graph=planned.graph))
    failure_block_id = planned.graph.failureBlockId
    events = bus.list(run.runId)

    assert run.status == "complete"
    assert runtime.attempts_by_block[failure_block_id] == [1, 2, 3, 4]
    assert [event.attempt for event in events if event.stageId == failure_block_id and event.kind == "error"] == [1, 2, 3]
    assert [event.attempt for event in events if event.stageId == failure_block_id and event.kind == "retry"] == [2, 3, 4]
    assert any(event.stageId == failure_block_id and event.kind == "stage-complete" and event.attempt == 4 for event in events)


def test_orchestrator_stops_when_retry_budget_is_exhausted():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="throughput vllm", forcedCaseId="vllm-throughput"))
    runtime = FailingUntilAttemptRuntime(pass_on_attempt=99)
    bus = EventBus()
    local_store = InMemoryStore()
    local_orchestrator = GlobalWorkflowOrchestrator(local_store, bus, block_runtime=runtime)

    run = local_orchestrator.create_run(RunCreateRequest(workflowId=planned.workflowId, planner=planned.planner, graph=planned.graph))
    failure_block_id = planned.graph.failureBlockId
    policy = planned.graph.loops[0]
    events = bus.list(run.runId)

    assert run.status == "error"
    assert runtime.attempts_by_block[failure_block_id] == list(range(1, policy.maxIterations + 1))
    assert any(event.stageId == failure_block_id and event.message == "Retry budget exhausted" for event in events)
    assert not any(event.stageId == failure_block_id and event.kind == "stage-complete" for event in events)
