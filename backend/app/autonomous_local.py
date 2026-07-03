from __future__ import annotations

import json
import os
import re
import selectors
import signal
import subprocess
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .models import ArtifactRef, AutonomousLocalRunRequest, AutonomousLocalRunResponse, AutonomousLocalStep, utc_now_iso


VALID_ENV_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
VALID_PYTHON_VERSION = re.compile(r"^3\.(10|11|12)$")
TAIL_LIMIT = 4000
ProgressCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class LocalExecutionSettings:
    mode: str = "autonomous-local"
    workspace: Path = Path("/root/workspace/agentic-ai-infra/runs/autonomous-local")
    conda_exe: Path = Path("/root/miniconda3/bin/conda")
    max_step_seconds: int = 1800
    no_progress_seconds: int = 120
    progress_interval_seconds: float = 5.0
    package_index_retry_url: str = "https://pypi.tuna.tsinghua.edu.cn/simple"

    @classmethod
    def from_env(cls) -> "LocalExecutionSettings":
        return cls(
            mode=os.getenv("AGENT_EXECUTION_MODE", "autonomous-local").strip().lower() or "autonomous-local",
            workspace=Path(os.getenv("AGENT_EXECUTION_WORKSPACE", "/root/workspace/agentic-ai-infra/runs/autonomous-local")),
            conda_exe=Path(os.getenv("AGENT_CONDA_EXE", "/root/miniconda3/bin/conda")),
            max_step_seconds=int(os.getenv("AGENT_EXECUTION_MAX_STEP_SECONDS", "1800")),
            no_progress_seconds=int(os.getenv("AGENT_EXECUTION_NO_PROGRESS_SECONDS", "120")),
            progress_interval_seconds=float(os.getenv("AGENT_EXECUTION_PROGRESS_INTERVAL_SECONDS", "5")),
            package_index_retry_url=os.getenv("AGENT_PACKAGE_INDEX_RETRY_URL", "https://pypi.tuna.tsinghua.edu.cn/simple"),
        )


class AutonomousLocalDeploymentRuntime:
    """Runs the local deployment sequence for from-zero model serving smoke tests."""

    def __init__(self, settings: LocalExecutionSettings | None = None) -> None:
        self.settings = settings or LocalExecutionSettings.from_env()

    def run(self, request: AutonomousLocalRunRequest, progress_callback: ProgressCallback | None = None) -> AutonomousLocalRunResponse:
        self._validate_request(request)
        run_id = f"autolocal-{uuid4().hex[:8]}"
        run_dir = (self.settings.workspace / run_id).resolve()
        model_dir = self._model_dir(request, run_dir)
        endpoint = f"http://127.0.0.1:{request.port}/v1"
        commands = self._build_commands(request, run_dir, model_dir)

        steps: list[AutonomousLocalStep] = []
        artifacts: list[ArtifactRef] = []
        inference_sample: dict[str, Any] | None = None
        optimization_results: list[dict[str, Any]] = []

        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "logs").mkdir(exist_ok=True)
        status = "complete"
        server_process: subprocess.Popen[str] | None = None
        try:
            step_total = len(commands)
            for step_index, item in enumerate(commands, start=1):
                if item["id"] == "start-vllm":
                    self._emit_progress(progress_callback, item, "step-start", step_index, step_total, "启动 vLLM 服务", "准备启动本地 OpenAI 兼容服务。", progress_pct=0)
                    step, server_process = self._start_server_step(item, run_dir)
                elif item["id"] == "wait-health":
                    self._emit_progress(progress_callback, item, "step-start", step_index, step_total, "等待服务健康", f"轮询 {endpoint}/models。", progress_pct=0)
                    step = self._wait_health_step(item, endpoint, run_dir)
                elif item["id"] == "inference-smoke":
                    self._emit_progress(progress_callback, item, "step-start", step_index, step_total, "执行推理冒烟测试", "向本地服务发送一次 chat completion。", progress_pct=0)
                    step, inference_sample = self._inference_step(item, endpoint, request.prompt, run_dir)
                elif item["id"].startswith("optimization-"):
                    self._emit_progress(progress_callback, item, "step-start", step_index, step_total, "执行 benchmark 候选", "向本地服务发送多次请求并记录延迟。", progress_pct=0)
                    step, result = self._optimization_step(item, endpoint, request.prompt, run_dir, request.benchmarkRequests)
                    if result is not None:
                        optimization_results.append(result)
                else:
                    step = self._run_step(item, run_dir, progress_callback, step_index, step_total)
                steps.append(step)
                if item["id"] in {"start-vllm", "wait-health", "inference-smoke"} or item["id"].startswith("optimization-"):
                    self._emit_progress(
                        progress_callback,
                        item,
                        "step-complete",
                        step_index,
                        step_total,
                        f"{item['title']} {'完成' if step.status == 'complete' else '失败'}",
                        step.stderrTail or step.stdoutTail or step.status,
                        progress_pct=100 if step.status == "complete" else 0,
                        metrics={"returnCode": step.returnCode or 0},
                    )
                if step.status == "error":
                    status = "error"
                    break
        except Exception as exc:  # noqa: BLE001 - preserve run artifact instead of crashing caller.
            status = "error"
            steps.append(
                AutonomousLocalStep(
                    id="runtime-error",
                    title="Runtime error",
                    status="error",
                    simulated=False,
                    requiresApproval=False,
                    stderrTail=str(exc),
                    startedAt=utc_now_iso(),
                    completedAt=utc_now_iso(),
                )
            )

        summary = {
            "runId": run_id,
            "status": status,
            "endpoint": endpoint,
            "serverPid": server_process.pid if server_process else None,
            "inferenceSample": inference_sample,
            "optimizationResults": optimization_results,
            "steps": [step.model_dump(mode="json") for step in steps],
        }
        summary_path = run_dir / "run.json"
        summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        artifacts.append(
            ArtifactRef(
                id=f"artifact-{run_id}-summary",
                kind="autonomous-local-run",
                name="Autonomous local deployment run summary",
                uri=str(summary_path),
                metadata={"endpoint": endpoint, "status": status, "serverPid": server_process.pid if server_process else None},
            )
        )
        return AutonomousLocalRunResponse(
            runId=run_id,
            status=status,
            executionMode=self.settings.mode,
            workspace=str(run_dir),
            steps=steps,
            artifacts=artifacts,
            endpoint=endpoint,
            inferenceSample=inference_sample,
            optimizationResults=optimization_results,
            nextActions=[
                f"Inspect {summary_path}",
                "Stop the vLLM process using the recorded serverPid when finished.",
            ],
        )

    def _validate_request(self, request: AutonomousLocalRunRequest) -> None:
        if not VALID_ENV_NAME.match(request.envName):
            raise ValueError("envName may only contain letters, numbers, dot, underscore, and dash.")
        if not VALID_PYTHON_VERSION.match(request.pythonVersion):
            raise ValueError("pythonVersion must be one of 3.10, 3.11, or 3.12.")
        if not 1024 <= request.port <= 65535:
            raise ValueError("port must be between 1024 and 65535.")
        if request.modelSource == "local":
            if not request.localModelPath:
                raise ValueError("localModelPath is required when modelSource=local.")
            local = Path(request.localModelPath).expanduser().resolve()
            if not str(local).startswith(("/root/workspace", "/mnt/c/Users/407407")):
                raise ValueError("localModelPath must stay under /root/workspace or the shared Windows workspace.")
        if request.modelSource != "local" and not request.modelId.strip():
            raise ValueError("modelId is required for remote model sources.")
        if not self.settings.conda_exe.exists():
            raise ValueError(f"Conda executable not found: {self.settings.conda_exe}")

    def _model_dir(self, request: AutonomousLocalRunRequest, run_dir: Path) -> Path:
        if request.modelSource == "local":
            return Path(request.localModelPath or "").expanduser().resolve()
        safe_name = request.modelId.replace("/", "--").replace(":", "-")
        return self.settings.workspace / "models" / safe_name

    def _build_commands(self, request: AutonomousLocalRunRequest, run_dir: Path, model_dir: Path) -> list[dict[str, Any]]:
        packages = list(request.installPackages) if request.installPackages else ["vllm==0.11.0", "huggingface_hub>=0.24.0"]
        if request.modelSource == "modelscope" and not any("modelscope" in item for item in packages):
            packages.append("modelscope>=1.18.0")
        needs_pytorch_preinstall = request.backend == "vllm" and any(item.startswith("vllm") for item in packages)

        download_code = self._download_code(request, model_dir)
        vllm_cmd = [
            str(self.settings.conda_exe),
            "run",
            "-n",
            request.envName,
            "python",
            "-m",
            "vllm.entrypoints.openai.api_server",
            "--model",
            str(model_dir),
            "--served-model-name",
            "autonomous-model",
            "--host",
            "127.0.0.1",
            "--port",
            str(request.port),
            "--max-model-len",
            str(request.maxModelLen),
            "--gpu-memory-utilization",
            str(request.gpuMemoryUtilization),
            "--trust-remote-code",
        ]
        steps = [
            {
                "id": "create-conda-env",
                "title": "Create or reuse conda environment",
                "command": [str(self.settings.conda_exe), "create", "-y", "-n", request.envName, f"python={request.pythonVersion}"],
                "skipIfEnvExists": request.reuseExistingEnv,
            },
            {
                "id": "upgrade-pip",
                "title": "Upgrade pip",
                "command": [str(self.settings.conda_exe), "run", "-n", request.envName, "python", "-m", "pip", "install", "--upgrade", "pip"],
            },
            {
                "id": "install-uv",
                "title": "Install uv package resolver",
                "command": [str(self.settings.conda_exe), "run", "-n", request.envName, "python", "-m", "pip", "install", "--upgrade", "uv"],
            },
        ]
        if needs_pytorch_preinstall:
            steps.append(
                {
                    "id": "install-pytorch-runtime",
                    "title": "Install PyTorch CUDA runtime",
                    "command": [
                        str(self.settings.conda_exe),
                        "run",
                        "-n",
                        request.envName,
                        "python",
                        "-m",
                        "uv",
                        "pip",
                        "install",
                        "--system",
                        "--index-url",
                        "https://download.pytorch.org/whl/cu128",
                        "torch==2.8.0",
                        "torchvision==0.23.0",
                        "torchaudio==2.8.0",
                    ],
                }
            )
        steps.extend(
            [
                {
                "id": "install-runtime-packages",
                "title": "Install runtime packages",
                "command": [
                    str(self.settings.conda_exe),
                    "run",
                    "-n",
                    request.envName,
                    "python",
                    "-m",
                    "uv",
                    "pip",
                    "install",
                    "--system",
                    "--index-strategy",
                    "unsafe-best-match",
                    "--extra-index-url",
                    "https://download.pytorch.org/whl/cu128",
                    *packages,
                ],
                },
                {
                    "id": "download-model",
                    "title": "Download or resolve model",
                    "command": [str(self.settings.conda_exe), "run", "-n", request.envName, "python", "-c", download_code],
                    "skip": request.modelSource == "local",
                },
                {"id": "start-vllm", "title": "Start vLLM OpenAI-compatible server", "command": vllm_cmd},
                {"id": "wait-health", "title": "Wait for /v1/models", "command": ["GET", f"http://127.0.0.1:{request.port}/v1/models"]},
                {"id": "inference-smoke", "title": "Run chat completion smoke test", "command": ["POST", f"http://127.0.0.1:{request.port}/v1/chat/completions"]},
            ]
        )
        for index in range(1, request.optimizationSteps + 1):
            max_tokens = max(32, 160 - (index * 32))
            candidate = {
                "iteration": index,
                "maxTokens": max_tokens,
                "temperature": 0.1,
                "requests": request.benchmarkRequests,
                "strategy": "Reduce response budget and compare latency/usage against previous candidate.",
            }
            steps.append(
                {
                    "id": f"optimization-{index}",
                    "title": f"Optimization candidate {index}",
                    "command": ["POST", f"http://127.0.0.1:{request.port}/v1/chat/completions", f"max_tokens={max_tokens}", f"requests={request.benchmarkRequests}"],
                    "candidate": candidate,
                }
            )
        return steps

    def _download_code(self, request: AutonomousLocalRunRequest, model_dir: Path) -> str:
        model_id = json.dumps(request.modelId)
        target = json.dumps(str(model_dir))
        workspace = json.dumps(str(self.settings.workspace))
        cache_seed = (
            "from pathlib import Path; import shutil; "
            f"target_path=Path({target}); workspace_path=Path({workspace}); "
            "target_path.mkdir(parents=True, exist_ok=True); "
            "safe_name=target_path.name; "
            "candidates=list(workspace_path.glob(f'autolocal-*/models/{safe_name}')); "
            "\nfor candidate in candidates:\n"
            "    if candidate.resolve() == target_path.resolve():\n"
            "        continue\n"
            "    for source in candidate.iterdir():\n"
            "        if source.is_file() and not source.name.endswith('.incomplete'):\n"
            "            dest = target_path / source.name\n"
            "            if (not dest.exists()) or dest.stat().st_size != source.stat().st_size:\n"
            "                shutil.copy2(source, dest)\n"
        )
        if request.modelSource == "modelscope":
            return (
                cache_seed
                + "from modelscope import snapshot_download; "
                f"snapshot_download({model_id}, local_dir={target}, max_workers=1); "
                f"print({target})"
            )
        return (
            cache_seed
            + "from huggingface_hub import snapshot_download; "
            f"snapshot_download(repo_id={model_id}, local_dir={target}, max_workers=1); "
            f"print({target})"
        )

    def _planned_step(self, item: dict[str, Any], run_dir: Path) -> AutonomousLocalStep:
        return AutonomousLocalStep(
            id=item["id"],
            title=item["title"],
            status="skipped" if item.get("skip") else "planned",
            command=item["command"],
            cwd=str(run_dir),
            simulated=True,
            requiresApproval=False,
            metadata={"executionMode": self.settings.mode, **({"candidate": item["candidate"]} if item.get("candidate") else {})},
        )

    def _run_step(
        self,
        item: dict[str, Any],
        run_dir: Path,
        progress_callback: ProgressCallback | None = None,
        step_index: int = 1,
        step_total: int = 1,
    ) -> AutonomousLocalStep:
        if item.get("skip"):
            step = self._skipped_step(item, run_dir, "Skipped by request.")
            self._emit_progress(progress_callback, item, "step-complete", step_index, step_total, "步骤已跳过", step.stdoutTail or "", progress_pct=100)
            return step
        if item.get("skipIfEnvExists") and self._conda_env_exists(item["command"][4]):
            step = self._skipped_step(item, run_dir, "Conda environment already exists.")
            self._emit_progress(progress_callback, item, "step-complete", step_index, step_total, "环境已存在，跳过创建", step.stdoutTail or "", progress_pct=100)
            return step

        attempts = self._command_attempts(item["command"])
        last_step: AutonomousLocalStep | None = None
        for attempt_index, command in enumerate(attempts, start=1):
            self._assert_allowed(command)
            if attempt_index > 1:
                self._emit_progress(
                    progress_callback,
                    item,
                    "step-progress",
                    step_index,
                    step_total,
                    "默认源无进展，切换镜像重试",
                    f"使用 {self.settings.package_index_retry_url} 重新执行当前安装步骤。",
                    progress_pct=5,
                    metrics={"attempt": attempt_index, "retryIndex": attempt_index - 1},
                )
            last_step = self._run_process_step(item, command, run_dir, progress_callback, step_index, step_total, attempt_index, len(attempts))
            if last_step.status == "complete":
                return last_step
            reason = str(last_step.metadata.get("failureReason", ""))
            if reason not in {"no-progress", "timeout"}:
                break
        return last_step or AutonomousLocalStep(
            id=item["id"],
            title=item["title"],
            status="error",
            command=item["command"],
            cwd=str(run_dir),
            simulated=False,
            requiresApproval=False,
            stderrTail="Step did not start.",
            startedAt=utc_now_iso(),
            completedAt=utc_now_iso(),
        )

    def _run_process_step(
        self,
        item: dict[str, Any],
        command: list[str],
        run_dir: Path,
        progress_callback: ProgressCallback | None,
        step_index: int,
        step_total: int,
        attempt_index: int,
        attempt_total: int,
    ) -> AutonomousLocalStep:
        started = utc_now_iso()
        stdout_chunks: deque[str] = deque(maxlen=80)
        stderr_chunks: deque[str] = deque(maxlen=80)
        env_path = self._env_path_from_command(command)
        cache_path = Path.home() / ".cache" / "uv"
        started_at = time.time()
        last_progress_at = started_at
        last_emit_at = 0.0
        last_sample = self._progress_sample(0, cache_path, env_path)
        failure_reason: str | None = None

        self._emit_progress(
            progress_callback,
            item,
            "step-start",
            step_index,
            step_total,
            f"开始：{item['title']}",
            self._command_for_display(command),
            progress_pct=0,
            metrics={"attempt": attempt_index, "attemptTotal": attempt_total},
        )

        process = subprocess.Popen(
            command,
            cwd=run_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        selector = selectors.DefaultSelector()
        if process.stdout is not None:
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
        if process.stderr is not None:
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")

        try:
            while True:
                now = time.time()
                for key, _ in selector.select(timeout=0.25):
                    chunk = key.fileobj.read1(4096) if hasattr(key.fileobj, "read1") else key.fileobj.read(4096)
                    if not chunk:
                        try:
                            selector.unregister(key.fileobj)
                        except Exception:  # noqa: BLE001 - descriptor may already be closed.
                            pass
                        continue
                    text = chunk.decode("utf-8", errors="replace")
                    if key.data == "stdout":
                        stdout_chunks.append(text)
                    else:
                        stderr_chunks.append(text)
                    last_progress_at = now

                return_code = process.poll()
                if return_code is not None:
                    self._drain_process_output(process, stdout_chunks, stderr_chunks)
                    status = "complete" if return_code == 0 else "error"
                    self._emit_progress(
                        progress_callback,
                        item,
                        "step-complete",
                        step_index,
                        step_total,
                        f"{item['title']} {'完成' if status == 'complete' else '失败'}",
                        self._tail("".join(stderr_chunks) or "".join(stdout_chunks) or f"returnCode={return_code}"),
                        progress_pct=100 if status == "complete" else 0,
                        metrics={"attempt": attempt_index, "returnCode": return_code},
                    )
                    return AutonomousLocalStep(
                        id=item["id"],
                        title=item["title"],
                        status=status,
                        command=command,
                        cwd=str(run_dir),
                        simulated=False,
                        requiresApproval=False,
                        stdoutTail=self._tail("".join(stdout_chunks)),
                        stderrTail=self._tail("".join(stderr_chunks)),
                        returnCode=return_code,
                        startedAt=started,
                        completedAt=utc_now_iso(),
                        metadata={"attempt": attempt_index, "attemptTotal": attempt_total},
                    )

                elapsed = now - started_at
                if elapsed > self.settings.max_step_seconds:
                    failure_reason = "timeout"
                    self._terminate_process_group(process)
                    break

                if now - last_emit_at >= self.settings.progress_interval_seconds:
                    sample = self._progress_sample(process.pid, cache_path, env_path)
                    changed = max(0, sample["ioBytes"] - last_sample["ioBytes"]) + max(0, sample["cacheBytes"] - last_sample["cacheBytes"]) + max(0, sample["envBytes"] - last_sample["envBytes"])
                    if changed > 0:
                        last_progress_at = now
                    idle_seconds = int(now - last_progress_at)
                    progress_pct = self._estimated_step_progress(elapsed, idle_seconds)
                    self._emit_progress(
                        progress_callback,
                        item,
                        "step-progress",
                        step_index,
                        step_total,
                        self._progress_message(item, changed, idle_seconds),
                        self._tail("".join(stderr_chunks) or "".join(stdout_chunks) or self._command_for_display(command)),
                        progress_pct=progress_pct,
                        metrics={
                            "attempt": attempt_index,
                            "attemptTotal": attempt_total,
                            "elapsedSeconds": int(elapsed),
                            "idleSeconds": idle_seconds,
                            "bytesChanged": changed,
                            **sample,
                        },
                    )
                    last_sample = sample
                    last_emit_at = now
                    if idle_seconds >= self.settings.no_progress_seconds:
                        failure_reason = "no-progress"
                        self._terminate_process_group(process)
                        break

            self._drain_process_output(process, stdout_chunks, stderr_chunks)
            detail = (
                f"超过 {self.settings.no_progress_seconds}s 没有检测到下载/写盘进展。"
                if failure_reason == "no-progress"
                else f"超过单步上限 {self.settings.max_step_seconds}s。"
            )
            self._emit_progress(
                progress_callback,
                item,
                "step-complete",
                step_index,
                step_total,
                f"{item['title']} 已中断",
                detail,
                progress_pct=0,
                metrics={"attempt": attempt_index, "failureReason": failure_reason or "terminated"},
            )
            return AutonomousLocalStep(
                id=item["id"],
                title=item["title"],
                status="error",
                command=command,
                cwd=str(run_dir),
                simulated=False,
                requiresApproval=False,
                stdoutTail=self._tail("".join(stdout_chunks)),
                stderrTail=detail,
                returnCode=process.returncode,
                startedAt=started,
                completedAt=utc_now_iso(),
                metadata={"attempt": attempt_index, "attemptTotal": attempt_total, "failureReason": failure_reason or "terminated"},
            )
        finally:
            selector.close()

    def _start_server_step(self, item: dict[str, Any], run_dir: Path) -> tuple[AutonomousLocalStep, subprocess.Popen[str] | None]:
        command = item["command"]
        self._assert_allowed(command)
        started = utc_now_iso()
        log_path = run_dir / "logs" / "vllm-server.log"
        log_file = log_path.open("w", encoding="utf-8")
        process = subprocess.Popen(command, cwd=run_dir, text=True, stdout=log_file, stderr=subprocess.STDOUT)
        return (
            AutonomousLocalStep(
                id=item["id"],
                title=item["title"],
                status="complete",
                command=command,
                cwd=str(run_dir),
                simulated=False,
                requiresApproval=False,
                stdoutTail=f"Started PID {process.pid}; log={log_path}",
                startedAt=started,
                completedAt=utc_now_iso(),
                metadata={"pid": process.pid, "log": str(log_path)},
            ),
            process,
        )

    def _wait_health_step(self, item: dict[str, Any], endpoint: str, run_dir: Path) -> AutonomousLocalStep:
        started = utc_now_iso()
        import urllib.request

        last_error = ""
        deadline = time.time() + min(self.settings.max_step_seconds, 600)
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{endpoint}/models", timeout=5) as response:
                    body = response.read().decode("utf-8")
                return AutonomousLocalStep(id=item["id"], title=item["title"], status="complete", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=False, stdoutTail=self._tail(body), startedAt=started, completedAt=utc_now_iso())
            except Exception as exc:  # noqa: BLE001 - keep polling until timeout.
                last_error = str(exc)
                time.sleep(2)
        return AutonomousLocalStep(id=item["id"], title=item["title"], status="error", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=False, stderrTail=last_error, startedAt=started, completedAt=utc_now_iso())

    def _inference_step(self, item: dict[str, Any], endpoint: str, prompt: str, run_dir: Path) -> tuple[AutonomousLocalStep, dict[str, Any] | None]:
        started = utc_now_iso()
        import urllib.request

        payload = {
            "model": "autonomous-model",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            "max_tokens": 128,
        }
        try:
            req = urllib.request.Request(f"{endpoint}/chat/completions", data=json.dumps(payload).encode("utf-8"), method="POST", headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as response:
                body = json.loads(response.read().decode("utf-8"))
            return (
                AutonomousLocalStep(id=item["id"], title=item["title"], status="complete", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=False, stdoutTail=self._tail(json.dumps(body, ensure_ascii=False)), startedAt=started, completedAt=utc_now_iso()),
                body,
            )
        except Exception as exc:  # noqa: BLE001
            return (
                AutonomousLocalStep(id=item["id"], title=item["title"], status="error", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=False, stderrTail=str(exc), startedAt=started, completedAt=utc_now_iso()),
                None,
            )

    def _optimization_step(
        self,
        item: dict[str, Any],
        endpoint: str,
        prompt: str,
        run_dir: Path,
        benchmark_requests: int,
    ) -> tuple[AutonomousLocalStep, dict[str, Any] | None]:
        started = utc_now_iso()
        import urllib.request

        candidate = dict(item.get("candidate") or {})
        max_tokens = int(candidate.get("maxTokens", 96))
        payload = {
            "model": "autonomous-model",
            "messages": [{"role": "user", "content": f"{prompt}\n\nAnswer briefly for benchmark candidate {candidate.get('iteration', 1)}."}],
            "temperature": float(candidate.get("temperature", 0.1)),
            "max_tokens": max_tokens,
        }
        latencies_ms: list[float] = []
        token_counts: list[int] = []
        samples: list[dict[str, Any]] = []
        try:
            for _ in range(benchmark_requests):
                request_started = time.perf_counter()
                req = urllib.request.Request(f"{endpoint}/chat/completions", data=json.dumps(payload).encode("utf-8"), method="POST", headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=180) as response:
                    body = json.loads(response.read().decode("utf-8"))
                latencies_ms.append(round((time.perf_counter() - request_started) * 1000, 2))
                usage = body.get("usage") if isinstance(body, dict) else {}
                total_tokens = int(usage.get("total_tokens", 0)) if isinstance(usage, dict) else 0
                token_counts.append(total_tokens)
                samples.append({"usage": usage, "id": body.get("id") if isinstance(body, dict) else None})
            ordered = sorted(latencies_ms)
            p50 = ordered[len(ordered) // 2]
            p95 = ordered[min(len(ordered) - 1, max(0, int(len(ordered) * 0.95) - 1))]
            result = {
                "iteration": int(candidate.get("iteration", 1)),
                "candidate": candidate,
                "requests": benchmark_requests,
                "latencyMs": {"p50": p50, "p95": p95, "avg": round(sum(latencies_ms) / len(latencies_ms), 2)},
                "totalTokens": sum(token_counts),
                "samples": samples[:3],
            }
            return (
                AutonomousLocalStep(
                    id=item["id"],
                    title=item["title"],
                    status="complete",
                    command=item["command"],
                    cwd=str(run_dir),
                    simulated=False,
                    requiresApproval=False,
                    stdoutTail=self._tail(json.dumps(result, ensure_ascii=False)),
                    startedAt=started,
                    completedAt=utc_now_iso(),
                    metadata={"candidate": candidate},
                ),
                result,
            )
        except Exception as exc:  # noqa: BLE001
            return (
                AutonomousLocalStep(
                    id=item["id"],
                    title=item["title"],
                    status="error",
                    command=item["command"],
                    cwd=str(run_dir),
                    simulated=False,
                    requiresApproval=False,
                    stderrTail=str(exc),
                    startedAt=started,
                    completedAt=utc_now_iso(),
                    metadata={"candidate": candidate},
                ),
                None,
            )

    def _command_attempts(self, command: list[str]) -> list[list[str]]:
        attempts = [list(command)]
        retry_url = self.settings.package_index_retry_url.strip()
        if retry_url and self._is_uv_pip_install(command) and "--index-url" not in command:
            retry_command = list(command)
            insert_at = retry_command.index("install") + 1 if "install" in retry_command else len(retry_command)
            retry_command[insert_at:insert_at] = ["--index-url", retry_url]
            attempts.append(retry_command)
        elif retry_url and self._is_pip_install(command) and "-i" not in command and "--index-url" not in command:
            retry_command = list(command)
            insert_at = retry_command.index("install") + 1 if "install" in retry_command else len(retry_command)
            retry_command[insert_at:insert_at] = ["-i", retry_url]
            attempts.append(retry_command)
        return attempts

    def _is_uv_pip_install(self, command: list[str]) -> bool:
        joined = " ".join(command)
        return " uv pip install " in f" {joined} "

    def _is_pip_install(self, command: list[str]) -> bool:
        joined = " ".join(command)
        return " python -m pip install " in f" {joined} "

    def _env_path_from_command(self, command: list[str]) -> Path | None:
        try:
            env_name = command[command.index("-n") + 1]
        except (ValueError, IndexError):
            return None
        return self.settings.conda_exe.parent.parent / "envs" / env_name

    def _progress_sample(self, pid: int, cache_path: Path, env_path: Path | None) -> dict[str, int]:
        return {
            "ioBytes": self._proc_io_bytes(pid),
            "cacheBytes": self._path_size(cache_path),
            "envBytes": self._path_size(env_path) if env_path else 0,
        }

    def _proc_io_bytes(self, pid: int) -> int:
        if pid <= 0:
            return 0
        io_path = Path("/proc") / str(pid) / "io"
        try:
            total = 0
            for line in io_path.read_text(encoding="utf-8").splitlines():
                key, _, value = line.partition(":")
                if key in {"read_bytes", "write_bytes", "rchar", "wchar"}:
                    total += int(value.strip())
            return total
        except Exception:  # noqa: BLE001 - process may exit while sampling.
            return 0

    def _path_size(self, path: Path | None) -> int:
        if path is None or not path.exists():
            return 0
        try:
            result = subprocess.run(["du", "-sb", str(path)], text=True, capture_output=True, timeout=15, check=False)
            if result.returncode != 0:
                return 0
            return int(result.stdout.split()[0])
        except Exception:  # noqa: BLE001 - size is telemetry only.
            return 0

    def _estimated_step_progress(self, elapsed_seconds: float, idle_seconds: int) -> int:
        elapsed_part = min(80, int((elapsed_seconds / max(self.settings.max_step_seconds, 1)) * 80))
        if idle_seconds > 0:
            elapsed_part = max(5, elapsed_part - min(20, idle_seconds // 6))
        return max(5, min(90, elapsed_part + 5))

    def _progress_message(self, item: dict[str, Any], changed_bytes: int, idle_seconds: int) -> str:
        if changed_bytes > 0:
            return f"{item['title']} 进行中，最近有 {self._format_bytes(changed_bytes)} 数据变化"
        return f"{item['title']} 等待中，{idle_seconds}s 未检测到下载/写盘变化"

    def _format_bytes(self, value: int) -> str:
        size = float(max(value, 0))
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.1f}{unit}" if unit != "B" else f"{int(size)}B"
            size /= 1024
        return f"{size:.1f}GB"

    def _terminate_process_group(self, process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except Exception:  # noqa: BLE001 - escalate if graceful stop fails.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except Exception:  # noqa: BLE001
                pass

    def _drain_process_output(self, process: subprocess.Popen[bytes], stdout_chunks: deque[str], stderr_chunks: deque[str]) -> None:
        try:
            stdout, stderr = process.communicate(timeout=1)
        except Exception:  # noqa: BLE001
            stdout, stderr = b"", b""
        if stdout:
            stdout_chunks.append(stdout.decode("utf-8", errors="replace"))
        if stderr:
            stderr_chunks.append(stderr.decode("utf-8", errors="replace"))

    def _command_for_display(self, command: list[str]) -> str:
        return " ".join(command)

    def _emit_progress(
        self,
        callback: ProgressCallback | None,
        item: dict[str, Any],
        kind: str,
        step_index: int,
        step_total: int,
        message: str,
        detail: str,
        *,
        progress_pct: int,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        if callback is None:
            return
        step_progress = max(0, min(100, int(progress_pct)))
        overall = int(((max(step_index - 1, 0) + (step_progress / 100)) / max(step_total, 1)) * 100)
        payload_metrics = {
            "stepId": item["id"],
            "stepTitle": item["title"],
            "stepIndex": step_index,
            "stepTotal": step_total,
            "stepProgressPct": step_progress,
            "progressPct": max(0, min(100, overall)),
            **(metrics or {}),
        }
        callback(
            {
                "kind": kind,
                "stepId": item["id"],
                "stepTitle": item["title"],
                "message": message,
                "detail": detail,
                "metrics": payload_metrics,
            }
        )

    def _conda_env_exists(self, env_name: str) -> bool:
        result = subprocess.run([str(self.settings.conda_exe), "env", "list", "--json"], text=True, capture_output=True, timeout=60, check=False)
        if result.returncode != 0:
            return False
        try:
            envs = json.loads(result.stdout).get("envs", [])
        except json.JSONDecodeError:
            return False
        return any(Path(env).name == env_name for env in envs)

    def _skipped_step(self, item: dict[str, Any], run_dir: Path, reason: str) -> AutonomousLocalStep:
        return AutonomousLocalStep(id=item["id"], title=item["title"], status="skipped", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=False, stdoutTail=reason, completedAt=utc_now_iso())

    def _assert_allowed(self, command: list[str]) -> None:
        if not command:
            raise ValueError("empty command")
        executable = Path(command[0]).name
        if executable != "conda":
            raise ValueError(f"unsupported command executable: {executable}")
        joined = " ".join(command).lower()
        blocked = [" rm ", " rmdir ", " sudo ", " mkfs", " shutdown", " reboot", "dd if=", "kubectl delete", "chmod -r"]
        if any(token in f" {joined} " for token in blocked):
            raise ValueError("unsupported command token")

    def _tail(self, value: str | bytes | None) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        return value[-TAIL_LIMIT:]
