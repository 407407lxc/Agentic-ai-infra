from app.block_runtime import BlockLocalAgentRuntime
from app.directive_compiler import DirectiveCompilerAgent
from app.llm_provider import AgentModelClient, AgentModelSettings, StaticAgentModelClient
from app.models import BlockInput, DirectiveCompileRequest, PlanWorkflowRequest
from app.planner import GlobalPlannerAgent


def test_agent_model_settings_defaults_to_disabled():
    client = AgentModelClient(AgentModelSettings())

    assert not client.enabled
    assert client.chat_json(agent="global_planner", task="noop", payload={}, schema_hint={}, fallback={"ok": True}) == {"ok": True}


def test_global_planner_can_be_enriched_by_agent_model():
    model = StaticAgentModelClient(
        {
            "global_planner": {
                "summary": ["cloud summary"],
                "recommendations": ["cloud recommendation"],
                "risks": ["cloud risk"],
                "reasoningTrace": ["cloud trace"],
            }
        }
    )

    response = GlobalPlannerAgent(agent_model=model).plan(PlanWorkflowRequest(prompt="local low vram", forcedCaseId="local-7b-low-vram"))

    assert response.planner.summary == ["cloud summary"]
    assert response.planner.recommendations == ["cloud recommendation"]
    assert any("Agent model" in item for item in response.reasoningTrace)
    assert model.calls[0]["agent"] == "global_planner"


def test_block_runtime_uses_agent_model_without_real_tool_execution():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="local low vram", forcedCaseId="local-7b-low-vram"))
    block = next(item for item in planned.graph.blocks if item.id == "service-deploy-local")
    model = StaticAgentModelClient(
        {
            "block_planner": {"goal": "model goal", "strategy": "model strategy", "assumptions": ["model assumption"], "failurePlan": ["model fallback"]},
            "worker": {"summary": "model worker summary", "nextHints": ["keep endpoint local"]},
            "artifact_reporter": {"summary": "model artifact summary", "artifactTags": ["cloud-agent"]},
        }
    )
    runtime = BlockLocalAgentRuntime(agent_model=model)

    plan = runtime.plan(block, planned.planner.title)
    result = runtime.execute(
        BlockInput(
            workflowId=planned.workflowId,
            runId="run-agent-model",
            block=block,
            globalConstraints={"failureBlockId": planned.graph.failureBlockId, "retryStrategy": planned.graph.retryStrategy},
        ),
        planned.planner.title,
    )

    assert plan.goal == "model goal"
    assert result.status == "complete"
    assert result.outputs["adapterCall"]["simulated"] is True
    assert result.outputs["adapterCall"]["requiresApproval"] is True
    assert result.metrics["agentModelUsed"] == 1
    assert result.artifacts[0].metadata["modelSummary"] == "model artifact summary"


def test_directive_compiler_can_use_agent_model_for_reasoning():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="throughput", forcedCaseId="vllm-throughput"))
    loop = planned.graph.loops[0]
    model = StaticAgentModelClient({"directive_compiler": {"reasoningTrace": ["cloud directive review"], "diffPreview": ["cloud diff"], "requiresApproval": True}})

    response = DirectiveCompilerAgent(agent_model=model).compile(
        planned.workflowId,
        planned.graph,
        DirectiveCompileRequest(text="max 2 iterations", scope="loop", targetId=loop.id),
    )

    assert response.diffPreview == ["cloud diff"]
    assert response.requiresApproval
    assert any("cloud directive review" in item for item in response.reasoningTrace)
