from pathlib import Path

from app.autonomous_local import AutonomousLocalDeploymentRuntime, LocalExecutionSettings
from app.block_runtime import _csv_list
from app.models import AutonomousLocalRunRequest


def _commands(runtime: AutonomousLocalDeploymentRuntime, request: AutonomousLocalRunRequest, tmp_path: Path):
    runtime._validate_request(request)
    run_dir = tmp_path / "autolocal-test"
    return runtime._build_commands(request, run_dir, runtime._model_dir(request, run_dir))


def test_runtime_package_list_keeps_comma_version_specifier_together():
    assert _csv_list("vllm==0.11.0,transformers>=4.55.2,<5,huggingface_hub>=0.24.0") == [
        "vllm==0.11.0",
        "transformers>=4.55.2,<5",
        "huggingface_hub>=0.24.0",
    ]


def test_autonomous_local_defaults_to_execute_mode():
    settings = LocalExecutionSettings()

    assert settings.mode == "autonomous-local"
    assert settings.workspace == Path("/root/workspace/agentic-ai-infra/runs/autonomous-local")


def test_autonomous_local_commands_include_optimization_steps(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )

    commands = _commands(
        runtime,
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen3-4B",
            modelSource="modelscope",
            envName="qwen3-4b-vllm-agent",
            port=8013,
            optimizationSteps=3,
            benchmarkRequests=2,
        ),
        tmp_path,
    )

    assert [step["id"] for step in commands if step["id"].startswith("optimization-")] == ["optimization-1", "optimization-2", "optimization-3"]


def test_autonomous_local_vllm_install_uses_uv_multi_index_strategy(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )

    commands = _commands(
        runtime,
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen3-4B",
            modelSource="modelscope",
            envName="qwen3-4b-vllm-agent",
            port=8013,
        ),
        tmp_path,
    )

    install_step = next(step for step in commands if step["id"] == "install-runtime-packages")
    assert "--index-strategy" in install_step["command"]
    assert "unsafe-best-match" in install_step["command"]


def test_autonomous_local_vllm_install_has_mirror_retry_attempt(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"), package_index_retry_url="https://mirror.example/simple")
    )

    commands = _commands(
        runtime,
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen3-4B",
            modelSource="modelscope",
            envName="qwen3-4b-vllm-agent",
            port=8013,
        ),
        tmp_path,
    )

    install_step = next(step for step in commands if step["id"] == "install-runtime-packages")
    attempts = runtime._command_attempts(install_step["command"])

    assert len(attempts) == 2
    assert attempts[1][attempts[1].index("--index-url") + 1] == "https://mirror.example/simple"
    assert "--extra-index-url" in attempts[1]


def test_autonomous_local_vllm_start_uses_safe_gpu_memory_utilization(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )

    commands = _commands(
        runtime,
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen2.5-0.5B-Instruct",
            modelSource="modelscope",
            envName="qwen25-05b-vllm-agent",
            port=8014,
            gpuMemoryUtilization=0.75,
        ),
        tmp_path,
    )

    start_step = next(step for step in commands if step["id"] == "start-vllm")
    assert "--gpu-memory-utilization" in start_step["command"]
    assert "0.75" in start_step["command"]


def test_autonomous_local_remote_models_use_workspace_cache(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(
        LocalExecutionSettings(workspace=tmp_path, conda_exe=Path("/root/miniconda3/bin/conda"))
    )

    commands = _commands(
        runtime,
        AutonomousLocalRunRequest(
            modelId="Qwen/Qwen3-4B",
            modelSource="modelscope",
            envName="qwen3-4b-vllm-agent",
            port=8013,
        ),
        tmp_path,
    )

    download_step = next(step for step in commands if step["id"] == "download-model")
    download_code = str(download_step["command"][-1])
    assert str(tmp_path / "models" / "Qwen--Qwen3-4B") in download_code
    assert "autolocal-*/models/{safe_name}" in download_code
    assert "not source.name.endswith('.incomplete')" in download_code
    assert "max_workers=1" in download_code


def test_autonomous_local_rejects_unsafe_env_name(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(LocalExecutionSettings(workspace=tmp_path))

    try:
        runtime.run(AutonomousLocalRunRequest(envName="../../bad"))
    except ValueError as exc:
        assert "envName" in str(exc)
    else:
        raise AssertionError("unsafe envName was accepted")


def test_autonomous_local_local_model_path_is_constrained(tmp_path):
    runtime = AutonomousLocalDeploymentRuntime(LocalExecutionSettings(workspace=tmp_path))

    try:
        runtime.run(AutonomousLocalRunRequest(modelSource="local", localModelPath="/etc"))
    except ValueError as exc:
        assert "localModelPath" in str(exc)
    else:
        raise AssertionError("unsafe localModelPath was accepted")
