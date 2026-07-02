from fastapi.testclient import TestClient

from app.block_runtime import BlockLocalAgentRuntime
from app.main import app, event_bus, store
from app.models import BlockInput, PlanWorkflowRequest
from app.planner import GlobalPlannerAgent
from app.skills import SkillRegistry


def setup_function():
    store.clear()
    event_bus.clear()


def test_skill_registry_selects_block_local_capabilities():
    registry = SkillRegistry()

    download_skills = registry.select_for_block("model-download", "python")
    deploy_skills = registry.select_for_block("service-deploy", "kubernetes")
    retrieval_skill = registry.primary_for_block("docs-retrieval", "web")

    assert download_skills[0].id == "model.download.snapshot"
    assert download_skills[0].safety.requiresApproval
    assert deploy_skills[0].id == "service.deploy.endpoint"
    assert "deployment" in deploy_skills[0].safety.sideEffects
    assert retrieval_skill is not None
    assert retrieval_skill.id == "docs.search.online"
    assert retrieval_skill.safety.simulatedByDefault is False


def test_block_plan_is_annotated_with_skills():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="local low vram", forcedCaseId="local-7b-low-vram"))
    block = next(item for item in planned.graph.blocks if item.id == "model-download")
    plan = BlockLocalAgentRuntime().plan(block, planned.planner.title)

    assert "model.download.snapshot" in plan.skills
    assert any(step.skillIds for step in plan.steps)
    assert all(instruction.skillId for step in plan.steps for instruction in step.instructions)


def test_worker_routes_adapter_call_through_selected_skill():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="local low vram", forcedCaseId="local-7b-low-vram"))
    block = next(item for item in planned.graph.blocks if item.id == "model-download")
    result = BlockLocalAgentRuntime().execute(
        BlockInput(
            workflowId=planned.workflowId,
            runId="run-skills",
            block=block,
            globalConstraints={"failureBlockId": planned.graph.failureBlockId, "retryStrategy": planned.graph.retryStrategy},
        ),
        planned.planner.title,
    )

    call = result.outputs["adapterCall"]
    assert call["skillId"] == "model.download.snapshot"
    assert call["requiresApproval"] is True
    assert "model.download.snapshot" in result.outputs["skills"]
    assert result.metrics["skillSelected"] == 1


def test_skill_catalog_api_and_block_skill_api():
    client = TestClient(app)

    catalog = client.get("/api/skills")
    assert catalog.status_code == 200
    assert any(skill["id"] == "service.deploy.endpoint" for skill in catalog.json()["skills"])

    filtered = client.get("/api/skills", params={"blockType": "latency-benchmark", "adapter": "python"})
    assert filtered.status_code == 200
    assert filtered.json()["skills"][0]["id"] == "benchmark.latency.measure"

    skill = client.get("/api/skills/model.download.snapshot")
    assert skill.status_code == 200
    assert skill.json()["safety"]["requiresApproval"] is True

    plan = client.post("/api/workflows/plan", json={"prompt": "local low vram", "forcedCaseId": "local-7b-low-vram"}).json()
    block_skills = client.get(f"/api/workflows/{plan['workflowId']}/blocks/model-download/skills")
    assert block_skills.status_code == 200
    assert block_skills.json()["skills"][0]["id"] == "model.download.snapshot"
