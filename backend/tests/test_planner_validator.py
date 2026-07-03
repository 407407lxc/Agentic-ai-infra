from app.llm_provider import StaticAgentModelClient
from app.models import PlanWorkflowRequest
from app.planner import GlobalPlannerAgent
from app.validator import GraphValidator


def test_planner_emits_graph_loops_and_edge_contracts():
    response = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="deploy local 7b with low vram"))

    assert response.workflowId == "local-7b-low-vram"
    assert response.graph.blocks
    assert response.graph.loops
    assert response.edgeContracts
    assert response.edgeContracts[0].producedArtifacts
    assert response.reasoningTrace


def test_planner_selects_qwen3_autonomous_local_graph_from_goal_prompt():
    response = GlobalPlannerAgent().plan(
        PlanWorkflowRequest(prompt="从零开始部署 Qwen3-4B 本地 vLLM 推理，benchmark，并进行 3 step 优化")
    )

    assert response.workflowId == "qwen3-4b-autonomous-local"
    assert response.graph.failureBlockId == "autonomous-local-deploy"
    assert any(block.type == "docs-retrieval" for block in response.graph.blocks)
    assert any(block.type == "autonomous-local-deploy" for block in response.graph.blocks)
    assert response.graph.loops[0].includedBlockIds == ["autonomous-local-deploy", "optimize-loop"]


def test_planner_selects_qwen25_lightweight_autonomous_local_graph_from_goal_prompt():
    response = GlobalPlannerAgent().plan(
        PlanWorkflowRequest(prompt="从零开始部署 Qwen/Qwen2.5-0.5B-Instruct 本地 vLLM 推理，benchmark，并进行 3 step 优化")
    )

    assert response.workflowId == "qwen2.5-0.5b-autonomous-local"
    assert response.graph.failureBlockId == "autonomous-local-deploy"
    deploy_block = next(block for block in response.graph.blocks if block.id == "autonomous-local-deploy")
    retrieval_block = next(block for block in response.graph.blocks if block.id == "docs-retrieval")
    assert deploy_block.params["modelId"] == "Qwen/Qwen2.5-0.5B-Instruct"
    assert deploy_block.params["envName"] == "qwen25-05b-vllm-agent"
    assert deploy_block.params["port"] == 8014
    assert deploy_block.params["gpuMemoryUtilization"] == 0.75
    assert "transformers<5" in deploy_block.params["runtimePackages"]
    assert "Qwen2.5-0.5B-Instruct" in retrieval_block.params["query"]
    assert response.graph.loops[0].id == "qwen25-local-deploy-retry-loop"


def test_planner_preserves_user_named_conda_env_for_autonomous_local_goal():
    agent_model = StaticAgentModelClient(
        {
            "global_planner": {
                "caseId": "qwen2.5-0.5b-autonomous-local",
                "confidence": 0.98,
                "autonomousLocal": {
                    "modelId": "Qwen/Qwen2.5-0.5B-Instruct",
                    "envName": "test1",
                    "isolateEnvPerRun": False,
                    "benchmarkRequests": 3,
                },
                "reasoningTrace": ["User explicitly requested conda environment test1."],
            }
        }
    )
    response = GlobalPlannerAgent(agent_model=agent_model).plan(
        PlanWorkflowRequest(prompt="在本机上创建名为test1的conda环境，并在该环境中完成/Qwen2.5-0.5B-Instruct的环境配置，推理部署，benchmark测试。")
    )

    deploy_block = next(block for block in response.graph.blocks if block.id == "autonomous-local-deploy")
    assert response.workflowId == "qwen2.5-0.5b-autonomous-local"
    assert deploy_block.params["modelId"] == "Qwen/Qwen2.5-0.5B-Instruct"
    assert deploy_block.params["envName"] == "test1"
    assert deploy_block.params["isolateEnvPerRun"] is False
    assert any("test1" in item for item in response.planner.summary)
    assert "Planner agent compiled" in response.reasoningTrace[0]


def test_qwen3_planner_accepts_existing_local_model_directive():
    response = GlobalPlannerAgent().plan(
        PlanWorkflowRequest(
            prompt=(
                "Qwen3-4B 本地已有，localModelPath=/root/workspace/agentic-ai-infra/"
                "runs/autonomous-local/models/Qwen--Qwen3-4B，跳过下载并用 vLLM 启动。"
            )
        )
    )

    block = next(item for item in response.graph.blocks if item.id == "autonomous-local-deploy")
    assert block.params["modelSource"] == "local"
    assert block.params["localModelPath"] == "/root/workspace/agentic-ai-infra/runs/autonomous-local/models/Qwen--Qwen3-4B"
    assert any("Local model directive" in item for item in response.planner.summary)


def test_validator_rejects_missing_edge_target():
    response = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="vllm throughput", forcedCaseId="vllm-throughput"))
    graph = response.graph.model_copy(deep=True)
    graph.edges[0].target = "missing-block"

    report = GraphValidator().validate(graph)

    assert not report.valid
    assert any("target" in issue.message for issue in report.issues)
