from app.directive_compiler import DirectiveCompilerAgent
from app.loop_controller import LoopPolicyController
from app.models import DirectiveCompileRequest, GlobalRunState, PlanWorkflowRequest
from app.planner import GlobalPlannerAgent


def test_loop_controller_allows_retry_under_policy_budget():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="gguf cpu", forcedCaseId="llamacpp-gguf-fallback"))
    graph = planned.graph
    policy = graph.loops[0]
    state = GlobalRunState(runId="run-loop", workflowId=planned.workflowId, status="running", loopAttempts={policy.id: 1})
    result = type("Result", (), {"status": "error", "blockId": graph.failureBlockId})()

    should_retry, selected = LoopPolicyController().should_retry(graph, state, result)

    assert should_retry
    assert selected.id == policy.id


def test_directive_compiler_updates_loop_budget_and_flags_frozen_params():
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="tensorrt rollback", forcedCaseId="tensorrt-rollback"))
    loop = planned.graph.loops[0]

    response = DirectiveCompilerAgent().compile(
        planned.workflowId,
        planned.graph,
        DirectiveCompileRequest(text="max 2 iterations but keep model frozen for production", scope="loop", targetId=loop.id),
    )

    assert response.patches
    assert response.patches[0].after == 2
    assert response.requiresApproval

