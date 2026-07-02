from pathlib import Path

from app.autonomous_local import AutonomousLocalDeploymentRuntime, LocalExecutionSettings
from app.models import AutonomousLocalRunRequest


def test_autonomous_local_defaults_to_planned_dry_run(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(mode="dry-run", workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )

    response = runtime.run(
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen2.5-0.5B-Instruct",
            envName="agentic-test-env",
            port=8011,
            dryRun=True,
        )
    )

    assert response.status == "planned"
    assert response.executionMode == "dry-run"
    assert response.endpoint == "http://127.0.0.1:8011/v1"
    assert any(step.id == "create-conda-env" for step in response.steps)
    assert any(step.id == "download-model" for step in response.steps)
    assert all(step.simulated for step in response.steps if step.status != "skipped")


def test_autonomous_local_dry_run_plans_optimization_steps(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(mode="dry-run", workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )

    response = runtime.run(
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen3-4B",
            modelSource="modelscope",
            envName="qwen3-4b-vllm-agent",
            port=8013,
            dryRun=True,
            optimizationSteps=3,
            benchmarkRequests=2,
        )
    )

    assert response.status == "planned"
    assert [step.id for step in response.steps if step.id.startswith("optimization-")] == ["optimization-1", "optimization-2", "optimization-3"]
    assert all(step.requiresApproval for step in response.steps)


def test_autonomous_local_vllm_install_uses_uv_multi_index_strategy(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(mode="dry-run", workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )

    response = runtime.run(
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen3-4B",
            modelSource="modelscope",
            envName="qwen3-4b-vllm-agent",
            port=8013,
            dryRun=True,
        )
    )

    install_step = next(step for step in response.steps if step.id == "install-runtime-packages")
    assert "--index-strategy" in install_step.command
    assert "unsafe-best-match" in install_step.command


def test_autonomous_local_remote_models_use_workspace_cache(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(mode="dry-run", workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )

    response = runtime.run(
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen3-4B",
            modelSource="modelscope",
            envName="qwen3-4b-vllm-agent",
            port=8013,
            dryRun=True,
        )
    )

    download_step = next(step for step in response.steps if step.id == "download-model")
    download_code = str(download_step.command[-1])
    assert str(tmp_path / "models" / "Qwen--Qwen3-4B") in download_code
    assert "autolocal-*/models/{safe_name}" in download_code
    assert "not source.name.endswith('.incomplete')" in download_code
    assert "max_workers=1" in download_code


def test_autonomous_local_rejects_unsafe_env_name(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(LocalExecutionSettings(mode="dry-run", workspace=tmp_path))

    try:
        runtime.run(AutonomousLocalRunRequest(envName="../../bad", dryRun=True))
    except ValueError as exc:
        assert "envName" in str(exc)
    else:
        raise AssertionError("unsafe envName was accepted")


def test_autonomous_local_local_model_path_is_constrained(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(LocalExecutionSettings(mode="dry-run", workspace=tmp_path))

    try:
        runtime.run(AutonomousLocalRunRequest(modelSource="local", localModelPath="/etc", dryRun=True))
    except ValueError as exc:
        assert "localModelPath" in str(exc)
    else:
        raise AssertionError("unsafe localModelPath was accepted")
