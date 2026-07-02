from pathlib import Path

from app.autonomous_local import AutonomousLocalDeploymentRuntime, LocalExecutionSettings
from app.block_runtime import BlockLocalAgentRuntime
from app.models import BlockInput, LoopContext, PlanWorkflowRequest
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
    local_runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(mode="dry-run", workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )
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
    assert result.outputs["autonomousLocal"]["status"] == "planned"
    assert [step["id"] for step in result.outputs["autonomousLocal"]["steps"] if step["id"].startswith("optimization-")] == ["optimization-1", "optimization-2", "optimization-3"]
    assert result.metrics["plannedOptimizationSteps"] == 3
