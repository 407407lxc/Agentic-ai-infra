import json

from app.block_runtime import BlockLocalAgentRuntime
from app.directive_compiler import DirectiveCompilerAgent
from app.llm_provider import AgentModelClient, AgentModelSettings, StaticAgentModelClient
from app.models import BlockInput, DirectiveCompileRequest, PlanWorkflowRequest
from app.planner import GlobalPlannerAgent


def test_agent_model_settings_defaults_to_disabled():
    client = AgentModelClient(AgentModelSettings())

    assert not client.enabled
    assert client.chat_json(agent="global_planner", task="noop", payload={}, schema_hint={}, fallback={"ok": True}) == {"ok": True}


def test_agent_model_settings_accepts_dashscope_env_aliases(monkeypatch):
    monkeypatch.delenv("AGENT_MODEL_PROVIDER", raising=False)
    monkeypatch.delenv("AGENT_MODEL_BASE_URL", raising=False)
    monkeypatch.delenv("AGENT_MODEL_NAME", raising=False)
    monkeypatch.delenv("AGENT_MODEL_API_KEY", raising=False)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    monkeypatch.setenv("DASHSCOPE_MODEL", "deepseek-v4")

    settings = AgentModelSettings.from_env()

    assert settings.provider == "openai_compatible"
    assert settings.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert settings.model == "deepseek-v4"
    assert settings.api_key == "sk-test"


def test_deepseek_v4_provider_path_supports_every_agent(monkeypatch):
    agent_names = [
        "global_planner",
        "block_planner",
        "worker",
        "critic",
        "repair",
        "artifact_reporter",
        "directive_compiler",
        "tbench_worker",
    ]
    captured: list[dict] = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "{\"ok\": true}"}}]}).encode("utf-8")

    def fake_urlopen(request, timeout):
        captured.append(
            {
                "url": request.full_url,
                "headers": dict(request.header_items()),
                "payload": json.loads(request.data.decode("utf-8")),
                "timeout": timeout,
            }
        )
        return FakeResponse()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = AgentModelClient(
        AgentModelSettings(
            provider="openai_compatible",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            model="deepseek-v4-flash",
            api_key="sk-test",
            agent_scope=tuple(agent_names),
        )
    )

    for agent_name in agent_names:
        assert client.chat_json(agent=agent_name, task="smoke", payload={}, schema_hint={}, fallback={}) == {"ok": True}

    assert len(captured) == len(agent_names)
    assert {item["url"] for item in captured} == {"https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"}
    assert {item["payload"]["model"] for item in captured} == {"deepseek-v4-flash"}
    assert all(item["headers"].get("Authorization") == "Bearer sk-test" for item in captured)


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
