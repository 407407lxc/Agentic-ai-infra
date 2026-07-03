from __future__ import annotations

import asyncio

from fastapi import BackgroundTasks, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .block_runtime import BlockLocalAgentRuntime
from .directive_compiler import DirectiveCompilerAgent
from .event_bus import EventBus
from .llm_provider import AgentModelClient, agent_prompt_trace_sink
from .loop_controller import LoopPolicyController
from .models import (
    AutonomousLocalRunRequest,
    DirectiveCompileRequest,
    PatchBlockRequest,
    PatchEdgeRequest,
    PatchLoopRequest,
    PatchResponse,
    PlanPatch,
    PlanWorkflowRequest,
    RetrievalRequest,
    RunCreateRequest,
    RetryRunRequest,
    SkillCatalogResponse,
    WorkflowAdapter,
)
from .autonomous_local import AutonomousLocalDeploymentRuntime
from .planner import GlobalPlannerAgent
from .presets import WORKFLOW_BLOCK_DEFINITIONS, edge_contracts
from .retrieval import OnlineRetrievalService
from .skills import SkillRegistry
from .store import InMemoryStore, WorkflowRecord
from .orchestrator import GlobalWorkflowOrchestrator


store = InMemoryStore()
event_bus = EventBus()
agent_model = AgentModelClient.from_env()
skill_registry = SkillRegistry()
retrieval_service = OnlineRetrievalService()
autonomous_local_runtime = AutonomousLocalDeploymentRuntime()
block_runtime = BlockLocalAgentRuntime(agent_model=agent_model, skill_registry=skill_registry, retrieval_service=retrieval_service, autonomous_local_runtime=autonomous_local_runtime)
planner_agent = GlobalPlannerAgent(agent_model=agent_model)
loop_controller = LoopPolicyController()
directive_compiler = DirectiveCompilerAgent(agent_model=agent_model)
orchestrator = GlobalWorkflowOrchestrator(store, event_bus, block_runtime, loop_controller, retrieval_service=retrieval_service)

app = FastAPI(title="Agentic AI Infra Backend", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://.*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ValueError)
async def value_error_handler(_, exc: ValueError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "service": "agentic-ai-infra-backend",
        "agentModel": agent_model.metadata(used=False),
        "execution": {"mode": autonomous_local_runtime.settings.mode, "workspace": str(autonomous_local_runtime.settings.workspace)},
        "skills": {"count": len(skill_registry.list())},
        "retrieval": {"memoryItems": len(retrieval_service.list_memory())},
    }


@app.post("/api/agents/autonomous-local/runs")
async def create_autonomous_local_run(request: AutonomousLocalRunRequest):
    try:
        return autonomous_local_runtime.run(request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/workflows/plan")
async def plan_workflow(request: PlanWorkflowRequest):
    if not request.forcedCaseId and not agent_model.enabled:
        raise HTTPException(
            status_code=422,
            detail=(
                "Planner agent model is disabled. Set AGENT_MODEL_PROVIDER/AGENT_MODEL_BASE_URL/AGENT_MODEL_NAME "
                "for free-form goal planning, or use forcedCaseId for deterministic demo cases."
            ),
        )
    agent_traces: list[dict] = []
    with agent_prompt_trace_sink(agent_traces.append):
        response = planner_agent.plan(request)
    response.agentTraces = agent_traces
    store.save_workflow(
        WorkflowRecord(
            workflow_id=response.workflowId,
            planner=response.planner,
            graph=response.graph,
            revision=response.revision,
            edge_contracts=response.edgeContracts,
        )
    )
    return response


@app.get("/api/skills")
async def list_skills(blockType: str | None = None, adapter: WorkflowAdapter | None = None, category: str | None = None):
    return SkillCatalogResponse(skills=skill_registry.list(block_type=blockType, adapter=adapter, category=category))


@app.get("/api/skills/{skill_id}")
async def get_skill(skill_id: str):
    skill = skill_registry.get(skill_id)
    if not skill:
        raise HTTPException(status_code=404, detail=f"Unknown skill: {skill_id}")
    return skill


@app.post("/api/retrieval/query")
async def retrieve_online(request: RetrievalRequest):
    try:
        return retrieval_service.retrieve(request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/retrieval/memory")
async def list_retrieval_memory(workflowId: str | None = None, runId: str | None = None, blockId: str | None = None):
    return {"memory": retrieval_service.list_memory(workflow_id=workflowId, run_id=runId, block_id=blockId)}


@app.post("/api/workflows/runs")
async def create_workflow_run(request: RunCreateRequest, background_tasks: BackgroundTasks):
    try:
        if request.background:
            run = orchestrator.create_run_record(request)
            background_tasks.add_task(orchestrator.run_to_completion_by_id, run.run_id)
            return orchestrator.run_response(run)
        return orchestrator.create_run(request)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/workflows/runs/{run_id}/retry")
async def retry_workflow_run(run_id: str, request: RetryRunRequest):
    try:
        block_id, attempt, events = orchestrator.retry_block(run_id, request.blockId, request.retryStrategy or request.graphDiff)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"runId": run_id, "blockId": block_id, "attempt": attempt, "accepted": True, "events": events}


@app.get("/api/workflows/runs/{run_id}")
async def get_workflow_run(run_id: str):
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Unknown run: {run_id}")
    return orchestrator.run_response(run)


@app.get("/api/workflows/runs/{run_id}/artifacts")
async def list_run_artifacts(run_id: str):
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Unknown run: {run_id}")
    return {"runId": run_id, "artifacts": run.artifacts}


@app.get("/api/workflows/{workflow_id}")
async def get_workflow(workflow_id: str):
    record = store.get_workflow(workflow_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Unknown workflow: {workflow_id}")
    return {
        "workflowId": record.workflow_id,
        "planner": record.planner,
        "graph": record.graph,
        "revision": record.revision,
        "edgeContracts": record.edge_contracts,
        "patches": record.patches,
    }


@app.get("/api/workflows/{workflow_id}/blocks/{block_id}/plan")
async def get_block_plan(workflow_id: str, block_id: str):
    record = store.get_workflow(workflow_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Unknown workflow: {workflow_id}")
    block = next((item for item in record.graph.blocks if item.id == block_id), None)
    if not block:
        raise HTTPException(status_code=404, detail=f"Unknown block: {block_id}")
    failure_strategy = record.graph.retryStrategy if block.id == record.graph.failureBlockId else None
    return block_runtime.plan(block, record.planner.title, failure_strategy)


@app.get("/api/workflows/{workflow_id}/blocks/{block_id}/skills")
async def get_block_skills(workflow_id: str, block_id: str):
    record = store.get_workflow(workflow_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Unknown workflow: {workflow_id}")
    block = next((item for item in record.graph.blocks if item.id == block_id), None)
    if not block:
        raise HTTPException(status_code=404, detail=f"Unknown block: {block_id}")
    definition = WORKFLOW_BLOCK_DEFINITIONS.get(block.type)
    adapter = block.adapter or (definition.adapter if definition else None)
    skills = skill_registry.select_for_block(block.type, adapter)
    return {"workflowId": workflow_id, "blockId": block_id, "skills": skills}


@app.get("/api/workflows/{workflow_id}/retrieval-memory")
async def get_workflow_retrieval_memory(workflow_id: str):
    _workflow_or_404(workflow_id)
    return {"workflowId": workflow_id, "memory": retrieval_service.list_memory(workflow_id=workflow_id)}


@app.patch("/api/workflows/{workflow_id}/blocks/{block_id}")
async def patch_block(workflow_id: str, block_id: str, request: PatchBlockRequest):
    record = _workflow_or_404(workflow_id)
    patched = []
    for block in record.graph.blocks:
        if block.id == block_id:
            before = block.params or {}
            block.params = {**before, **request.params}
            patch = PlanPatch(id=f"patch-{block_id}-params", scope="block", targetId=block_id, operation="update", before=before, after=block.params, reason=request.reason or "Block params updated.", requiresApproval=False)
            record.patches.append(patch)
            patched.append(patch)
    if not patched:
        raise HTTPException(status_code=404, detail=f"Unknown block: {block_id}")
    record.revision = _next_revision(record.revision)
    return PatchResponse(workflowId=workflow_id, targetId=block_id, revision=record.revision, graph=record.graph, patches=patched)


@app.patch("/api/workflows/{workflow_id}/edges/{edge_id}")
async def patch_edge(workflow_id: str, edge_id: str, request: PatchEdgeRequest):
    record = _workflow_or_404(workflow_id)
    patched = []
    for item in record.graph.edges:
        if item.id == edge_id:
            before = item.model_dump(mode="json")
            if request.kind is not None:
                item.kind = request.kind
            if request.label is not None:
                item.label = request.label
            if request.condition is not None:
                item.condition = request.condition
            after = item.model_dump(mode="json")
            patch = PlanPatch(id=f"patch-{edge_id}", scope="workflow", targetId=edge_id, operation="update", before=before, after=after, reason=request.reason or "Edge semantics updated.", requiresApproval=item.kind in {"rollback", "human-approval"})
            record.patches.append(patch)
            patched.append(patch)
    if not patched:
        raise HTTPException(status_code=404, detail=f"Unknown edge: {edge_id}")
    record.edge_contracts = edge_contracts(record.graph)
    record.revision = _next_revision(record.revision)
    return PatchResponse(workflowId=workflow_id, targetId=edge_id, revision=record.revision, graph=record.graph, patches=patched)


@app.patch("/api/workflows/{workflow_id}/loops/{loop_id}")
async def patch_loop(workflow_id: str, loop_id: str, request: PatchLoopRequest):
    record = _workflow_or_404(workflow_id)
    patched = []
    updates = request.model_dump(exclude_none=True)
    updates.pop("reason", None)
    for item in record.graph.loops:
        if item.id == loop_id:
            before = item.model_dump(mode="json")
            for key, value in updates.items():
                setattr(item, key, value)
            after = item.model_dump(mode="json")
            patch = PlanPatch(id=f"patch-{loop_id}", scope="loop", targetId=loop_id, operation="update", before=before, after=after, reason=request.reason or "Loop policy updated.", requiresApproval=bool(item.humanApprovalRequired))
            record.patches.append(patch)
            patched.append(patch)
    if not patched:
        raise HTTPException(status_code=404, detail=f"Unknown loop: {loop_id}")
    record.revision = _next_revision(record.revision)
    return PatchResponse(workflowId=workflow_id, targetId=loop_id, revision=record.revision, graph=record.graph, patches=patched)


@app.post("/api/workflows/{workflow_id}/directives/compile")
async def compile_directive(workflow_id: str, request: DirectiveCompileRequest):
    record = _workflow_or_404(workflow_id)
    agent_traces: list[dict] = []
    with agent_prompt_trace_sink(agent_traces.append):
        response = directive_compiler.compile(workflow_id, record.graph, request)
    response.agentTraces = agent_traces
    if not request.dryRun:
        record.patches.extend(response.patches)
        record.revision = _next_revision(record.revision)
    return response


@app.websocket("/ws/workflows/runs/{run_id}/events")
async def workflow_run_events(websocket: WebSocket, run_id: str):
    await websocket.accept()
    if not store.get_run(run_id):
        await websocket.close(code=4404)
        return
    sent = 0
    while True:
        events = event_bus.list(run_id)
        for event in events[sent:]:
            try:
                await websocket.send_json(event.model_dump(mode="json"))
                await asyncio.sleep(0.03)
            except WebSocketDisconnect:
                return
        sent = len(events)
        run = store.get_run(run_id)
        if run is None or run.state.status in {"complete", "error", "stopped"}:
            latest = event_bus.list(run_id)
            for event in latest[sent:]:
                try:
                    await websocket.send_json(event.model_dump(mode="json"))
                except WebSocketDisconnect:
                    return
            break
        await asyncio.sleep(0.5)
    try:
        await websocket.close()
    except RuntimeError:
        pass


def _workflow_or_404(workflow_id: str):
    record = store.get_workflow(workflow_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"Unknown workflow: {workflow_id}")
    return record


def _next_revision(current: str) -> str:
    try:
        number = int(current.rsplit("-", 1)[-1])
    except ValueError:
        number = 1
    return f"plan-rev-{number + 1:03d}"
