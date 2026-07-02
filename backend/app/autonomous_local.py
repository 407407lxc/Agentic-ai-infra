from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from .models import ArtifactRef, AutonomousLocalRunRequest, AutonomousLocalRunResponse, AutonomousLocalStep, utc_now_iso


SAFE_ENV_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_PYTHON_VERSION = re.compile(r"^3\.(10|11|12)$")
TAIL_LIMIT = 4000


@dataclass(frozen=True)
class LocalExecutionSettings:
    mode: str = "dry-run"
    workspace: Path = Path("/root/workspace/agentic-ai-runs")
    conda_exe: Path = Path("/root/miniconda3/bin/conda")
    max_step_seconds: int = 1800

    @classmethod
    def from_env(cls) -> "LocalExecutionSettings":
        return cls(
            mode=os.getenv("AGENT_EXECUTION_MODE", "dry-run").strip().lower() or "dry-run",
            workspace=Path(os.getenv("AGENT_EXECUTION_WORKSPACE", "/root/workspace/agentic-ai-runs")),
            conda_exe=Path(os.getenv("AGENT_CONDA_EXE", "/root/miniconda3/bin/conda")),
            max_step_seconds=int(os.getenv("AGENT_EXECUTION_MAX_STEP_SECONDS", "1800")),
        )

    @property
    def can_execute(self) -> bool:
        return self.mode == "autonomous-local"


class AutonomousLocalDeploymentRuntime:
    """A constrained local runbook for from-zero model deployment smoke tests.

    This does not execute arbitrary model-generated shell. It executes a fixed
    allowlisted sequence: conda env, package install, model download, vLLM launch,
    health check, and one OpenAI-compatible inference request.
    """

    def __init__(self, settings: LocalExecutionSettings | None = None) -> None:
        self.settings = settings or LocalExecutionSettings.from_env()

    def run(self, request: AutonomousLocalRunRequest) -> AutonomousLocalRunResponse:
        self._validate_request(request)
        run_id = f"autolocal-{uuid4().hex[:8]}"
        run_dir = (self.settings.workspace / run_id).resolve()
        model_dir = self._model_dir(request, run_dir)
        endpoint = f"http://127.0.0.1:{request.port}/v1"
        commands = self._build_commands(request, run_dir, model_dir)
        dry_run = request.dryRun or not self.settings.can_execute

        steps: list[AutonomousLocalStep] = []
        artifacts: list[ArtifactRef] = []
        inference_sample: dict[str, Any] | None = None
        optimization_results: list[dict[str, Any]] = []

        if dry_run:
            for item in commands:
                steps.append(self._planned_step(item, run_dir))
            return AutonomousLocalRunResponse(
                runId=run_id,
                status="planned",
                executionMode=self.settings.mode,
                workspace=str(run_dir),
                steps=steps,
                endpoint=endpoint,
                optimizationResults=optimization_results,
                nextActions=[
                    "Set AGENT_EXECUTION_MODE=autonomous-local and dryRun=false to execute.",
                    "Use a small model first, then increase model size once the runbook is verified.",
                ],
            )

        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "logs").mkdir(exist_ok=True)
        status = "complete"
        server_process: subprocess.Popen[str] | None = None
        try:
            for item in commands:
                if item["id"] == "start-vllm":
                    step, server_process = self._start_server_step(item, run_dir)
                elif item["id"] == "wait-health":
                    step = self._wait_health_step(item, endpoint, run_dir)
                elif item["id"] == "inference-smoke":
                    step, inference_sample = self._inference_step(item, endpoint, request.prompt, run_dir)
                elif item["id"].startswith("optimization-"):
                    step, result = self._optimization_step(item, endpoint, request.prompt, run_dir, request.benchmarkRequests)
                    if result is not None:
                        optimization_results.append(result)
                else:
                    step = self._run_step(item, run_dir)
                steps.append(step)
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
                    requiresApproval=True,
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
        if not SAFE_ENV_NAME.match(request.envName):
            raise ValueError("envName may only contain letters, numbers, dot, underscore, and dash.")
        if not SAFE_PYTHON_VERSION.match(request.pythonVersion):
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
        if not self.settings.conda_exe.exists() and not request.dryRun:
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
            requiresApproval=True,
            metadata={"executionMode": self.settings.mode, **({"candidate": item["candidate"]} if item.get("candidate") else {})},
        )

    def _run_step(self, item: dict[str, Any], run_dir: Path) -> AutonomousLocalStep:
        if item.get("skip"):
            return self._skipped_step(item, run_dir, "Skipped by request.")
        if item.get("skipIfEnvExists") and self._conda_env_exists(item["command"][4]):
            return self._skipped_step(item, run_dir, "Conda environment already exists.")
        started = utc_now_iso()
        command = item["command"]
        self._assert_allowed(command)
        completed = None
        try:
            result = subprocess.run(
                command,
                cwd=run_dir,
                text=True,
                capture_output=True,
                timeout=self.settings.max_step_seconds,
                check=False,
            )
            completed = utc_now_iso()
            return AutonomousLocalStep(
                id=item["id"],
                title=item["title"],
                status="complete" if result.returncode == 0 else "error",
                command=command,
                cwd=str(run_dir),
                simulated=False,
                requiresApproval=True,
                stdoutTail=self._tail(result.stdout),
                stderrTail=self._tail(result.stderr),
                returnCode=result.returncode,
                startedAt=started,
                completedAt=completed,
            )
        except subprocess.TimeoutExpired as exc:
            return AutonomousLocalStep(
                id=item["id"],
                title=item["title"],
                status="error",
                command=command,
                cwd=str(run_dir),
                simulated=False,
                requiresApproval=True,
                stdoutTail=self._tail(exc.stdout or ""),
                stderrTail=f"Timed out after {self.settings.max_step_seconds}s",
                startedAt=started,
                completedAt=utc_now_iso(),
            )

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
                requiresApproval=True,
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
                return AutonomousLocalStep(id=item["id"], title=item["title"], status="complete", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=True, stdoutTail=self._tail(body), startedAt=started, completedAt=utc_now_iso())
            except Exception as exc:  # noqa: BLE001 - keep polling until timeout.
                last_error = str(exc)
                time.sleep(2)
        return AutonomousLocalStep(id=item["id"], title=item["title"], status="error", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=True, stderrTail=last_error, startedAt=started, completedAt=utc_now_iso())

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
                AutonomousLocalStep(id=item["id"], title=item["title"], status="complete", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=True, stdoutTail=self._tail(json.dumps(body, ensure_ascii=False)), startedAt=started, completedAt=utc_now_iso()),
                body,
            )
        except Exception as exc:  # noqa: BLE001
            return (
                AutonomousLocalStep(id=item["id"], title=item["title"], status="error", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=True, stderrTail=str(exc), startedAt=started, completedAt=utc_now_iso()),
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
                    requiresApproval=True,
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
                    requiresApproval=True,
                    stderrTail=str(exc),
                    startedAt=started,
                    completedAt=utc_now_iso(),
                    metadata={"candidate": candidate},
                ),
                None,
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
        return AutonomousLocalStep(id=item["id"], title=item["title"], status="skipped", command=item["command"], cwd=str(run_dir), simulated=False, requiresApproval=True, stdoutTail=reason, completedAt=utc_now_iso())

    def _assert_allowed(self, command: list[str]) -> None:
        if not command:
            raise ValueError("empty command")
        executable = Path(command[0]).name
        if executable != "conda":
            raise ValueError(f"command is not allowlisted: {executable}")
        joined = " ".join(command).lower()
        blocked = [" rm ", " rmdir ", " sudo ", " mkfs", " shutdown", " reboot", "dd if=", "kubectl delete", "chmod -r"]
        if any(token in f" {joined} " for token in blocked):
            raise ValueError("blocked dangerous command token")

    def _tail(self, value: str | bytes | None) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        return value[-TAIL_LIMIT:]
