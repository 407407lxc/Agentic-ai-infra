from app.block_runtime import BlockLocalAgentRuntime
from app.llm_provider import StaticAgentModelClient
from app.models import AutonomousLocalRunResponse, AutonomousLocalStep, BlockInput, LoopContext, PlanWorkflowRequest
from app.planner import GlobalPlannerAgent


def test_block_runtime_returns_error_then_repaired_result_for_failure_block():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="local low vram", forcedCaseId="local-7b-low-vram"))
    graph = planned.graph
    block = next(item for item in graph.blocks if item.id == graph.failureBlockId)
    runtime = BlockLocalAgentRuntime()

    first = runtime.execute(
        BlockInput(
            workflowId=planned.workflowId,
            runId="run-test",
            block=block,
            globalConstraints={"failureBlockId": graph.failureBlockId, "retryStrategy": graph.retryStrategy},
        ),
        planned.planner.title,
    )
    second = runtime.execute(
        BlockInput(
            workflowId=planned.workflowId,
            runId="run-test",
            block=block,
            globalConstraints={"failureBlockId": graph.failureBlockId, "retryStrategy": graph.retryStrategy},
            loopContext=LoopContext(loopId=graph.loops[-1].id, attempt=2, maxIterations=graph.loops[-1].maxIterations),
        ),
        planned.planner.title,
    )

    assert first.status == "error"
    assert first.errors
    assert first.patches
    assert second.status == "complete"
    assert second.artifacts


def test_block_plan_exposes_level_1_2_3_structure():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="local low vram", forcedCaseId="local-7b-low-vram"))
    block = next(item for item in planned.graph.blocks if item.type == "service-deploy")

    plan = BlockLocalAgentRuntime().plan(block, planned.planner.title)

    assert plan.blockId == block.id
    assert len(plan.steps) >= 3
    assert any(step.instructions for step in plan.steps)
    assert any(instruction.commandTemplate for step in plan.steps for instruction in step.instructions)


def test_autonomous_local_deploy_block_runs_through_block_runtime(tmp_path):
    planned = GlobalPlannerAgent().plan(
        PlanWorkflowRequest(
            prompt="from zero deploy Qwen3-4B locally with vLLM and perform 3 step optimization",
        )
    )
    block = next(item for item in planned.graph.blocks if item.type == "autonomous-local-deploy")
    local_runtime = StubAutonomousLocalRuntime(tmp_path)
    runtime = BlockLocalAgentRuntime(autonomous_local_runtime=local_runtime)

    result = runtime.execute(
        BlockInput(
            workflowId=planned.workflowId,
            runId="run-qwen3-test",
            block=block,
            globalConstraints={"failureBlockId": planned.graph.failureBlockId, "retryStrategy": planned.graph.retryStrategy},
        ),
        planned.planner.title,
    )

    assert planned.planner.id == "qwen3-4b-autonomous-local"
    assert result.status == "complete"
    assert result.outputs["autonomousLocal"]["status"] == "complete"
    assert [step["id"] for step in result.outputs["autonomousLocal"]["steps"] if step["id"].startswith("optimization-")] == ["optimization-1", "optimization-2", "optimization-3"]
    assert result.metrics["plannedOptimizationSteps"] == 3
    assert local_runtime.requests[0].dryRun is False


def test_autonomous_local_deploy_uses_explicit_user_conda_env_without_suffix(tmp_path):
    agent_model = StaticAgentModelClient(
        {
            "global_planner": {
                "caseId": "qwen2.5-0.5b-autonomous-local",
                "autonomousLocal": {
                    "modelId": "Qwen/Qwen2.5-0.5B-Instruct",
                    "envName": "test1",
                    "isolateEnvPerRun": False,
                },
            }
        }
    )
    planned = GlobalPlannerAgent(agent_model=agent_model).plan(
        PlanWorkflowRequest(
            prompt="在本机上创建名为test1的conda环境，并在该环境中完成/Qwen2.5-0.5B-Instruct的环境配置，推理部署，benchmark测试。",
        )
    )
    block = next(item for item in planned.graph.blocks if item.type == "autonomous-local-deploy")
    local_runtime = StubAutonomousLocalRuntime(tmp_path)
    runtime = BlockLocalAgentRuntime(autonomous_local_runtime=local_runtime)

    result = runtime.execute(
        BlockInput(
            workflowId=planned.workflowId,
            runId="run-qwen25-test",
            block=block,
            globalConstraints={"failureBlockId": planned.graph.failureBlockId, "retryStrategy": planned.graph.retryStrategy},
        ),
        planned.planner.title,
    )

    assert result.status == "complete"
    assert local_runtime.requests[0].envName == "test1"
    assert result.metrics["envName"] == "test1"


class StubAutonomousLocalRuntime:
    def __init__(self, workspace) -> None:
        self.workspace = workspace
        self.settings = type("Settings", (), {"mode": "autonomous-local", "workspace": workspace})()
        self.requests = []

    def run(self, request):
        self.requests.append(request)
        steps = [
            AutonomousLocalStep(
                id=f"optimization-{index}",
                title=f"Optimization candidate {index}",
                status="complete",
                command=["POST", f"http://127.0.0.1:{request.port}/v1/chat/completions"],
                cwd=str(self.workspace),
                simulated=False,
                requiresApproval=False,
            )
            for index in range(1, request.optimizationSteps + 1)
        ]
        return AutonomousLocalRunResponse(
            runId="autolocal-test",
            status="complete",
            executionMode="autonomous-local",
            workspace=str(self.workspace),
            steps=steps,
            endpoint=f"http://127.0.0.1:{request.port}/v1",
            optimizationResults=[{"iteration": index} for index in range(1, request.optimizationSteps + 1)],
        )
