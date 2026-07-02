from fastapi.testclient import TestClient

from app.event_bus import EventBus
from app.main import app, event_bus, orchestrator, retrieval_service, store
from app.models import BlockInput, BlockResult, ErrorTrace, PlanWorkflowRequest, RetrievalKeyInstruction, RetrievalResponse, RetrievalSource, RunCreateRequest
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

    artifacts = client.get(f"/api/workflows/runs/{run_id}/artifacts")
    assert artifacts.status_code == 200
    assert artifacts.json()["artifacts"]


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
