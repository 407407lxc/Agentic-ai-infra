#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_DIR = Path("/root/workspace/agentic-ai-infra")
DEFAULT_MODEL_PATH = Path("/root/workspace/DFlashQuant/models/qwen3_4b_awq_hf")
DEFAULT_SOURCE_ENV = "qwen3_lora_vllm_agent"
CONDA = Path("/root/miniconda3/bin/conda")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Recorder:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.events_path = run_dir / "events.jsonl"
        self.log_path = run_dir / "run.log"
        self.lock = threading.Lock()

    def event(self, step: str, status: str, message: str, **payload: Any) -> None:
        item = {"ts": utc_now(), "step": step, "status": status, "message": message, "payload": payload}
        with self.lock:
            with self.events_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(f"[{item['ts']}] {step} {status}: {message}\n")
        print(f"{step} {status}: {message}", flush=True)


def run_cmd(rec: Recorder, step: str, cmd: list[str], cwd: Path | None = None, timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    rec.event(step, "running", " ".join(cmd), cwd=str(cwd or Path.cwd()))
    started = time.time()
    result = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=timeout, check=False)
    duration = round(time.time() - started, 2)
    (rec.run_dir / f"{step}.stdout.log").write_text(result.stdout, encoding="utf-8", errors="replace")
    (rec.run_dir / f"{step}.stderr.log").write_text(result.stderr, encoding="utf-8", errors="replace")
    status = "complete" if result.returncode == 0 else "error"
    rec.event(step, status, f"returnCode={result.returncode} duration={duration}s", stdoutTail=result.stdout[-800:], stderrTail=result.stderr[-800:])
    if result.returncode != 0:
        raise RuntimeError(f"{step} failed: {result.stderr[-1000:]}")
    return result


def write_goal_prompt(run_dir: Path, args: argparse.Namespace) -> str:
    prompt = f"""# Goal Prompt

You are the agent controller for a local deployment acceptance run.

Objective: From zero local runtime state, deploy Qwen3-4B locally, run an OpenAI-compatible inference smoke test, benchmark it, then perform exactly three optimization loops.

Hard constraints:
- Use block-local runtime boundaries: planner, worker/tool router, critic/verifier, repair, reporter.
- Do not issue destructive commands.
- Use a new or isolated conda runtime environment.
- Use local WSL workspace artifacts and logs.
- Model: Qwen3-4B AWQ local checkpoint at `{args.model_path}`.
- Serving runtime: vLLM OpenAI-compatible API.
- Benchmark must produce p50/p95 latency, requests/s, output tokens/s, success count.
- Each optimization loop must change at least one runtime/benchmark parameter and explain why.

Acceptance criteria:
- `/v1/models` responds HTTP 200.
- `/v1/chat/completions` returns a non-empty assistant message.
- Baseline benchmark and three optimization iterations are recorded.
- Final report identifies best iteration and contains reproduction commands.
"""
    (run_dir / "goal_prompt.md").write_text(prompt, encoding="utf-8")
    return prompt


def call_agent(rec: Recorder, prompt: str) -> dict[str, Any]:
    api_key = os.getenv("DASHSCOPE_API_KEY") or os.getenv("AGENT_MODEL_API_KEY")
    if not api_key:
        rec.event("agent-plan", "skipped", "No DASHSCOPE_API_KEY/AGENT_MODEL_API_KEY in environment.")
        return {"skipped": True}
    payload = {
        "model": os.getenv("AGENT_MODEL_NAME", "deepseek-v4-flash"),
        "messages": [
            {"role": "system", "content": "Return JSON only. You are a deployment planner/critic for a safe local runbook."},
            {"role": "user", "content": prompt + "\nReturn JSON with keys: plan, risks, optimizationPolicy, acceptanceChecks."},
        ],
        "temperature": 0.2,
        "max_tokens": 1200,
    }
    req = urllib.request.Request(
        os.getenv("AGENT_MODEL_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            data = json.loads(response.read().decode("utf-8"))
        raw = data["choices"][0]["message"]["content"]
        (rec.run_dir / "agent_response.raw.txt").write_text(raw, encoding="utf-8")
        parsed = extract_json(raw)
        (rec.run_dir / "agent_response.json").write_text(json.dumps(parsed, indent=2, ensure_ascii=False), encoding="utf-8")
        rec.event("agent-plan", "complete", "Agent returned structured plan.", model=payload["model"])
        return parsed
    except Exception as exc:  # noqa: BLE001
        rec.event("agent-plan", "error", str(exc))
        return {"error": str(exc)}


def extract_json(raw: str) -> dict[str, Any]:
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        return json.loads(raw[start : end + 1])
    return {"raw": raw}


def env_exists(env_name: str) -> bool:
    result = subprocess.run([str(CONDA), "env", "list", "--json"], text=True, capture_output=True, check=False)
    if result.returncode != 0:
        return False
    return any(Path(item).name == env_name for item in json.loads(result.stdout).get("envs", []))


def prepare_env(rec: Recorder, env_name: str, source_env: str) -> None:
    if env_exists(env_name):
        rec.event("conda-env", "skipped", f"Environment already exists: {env_name}")
        return
    if env_exists(source_env):
        run_cmd(rec, "conda-env", [str(CONDA), "create", "-y", "-n", env_name, "--clone", source_env], timeout=3600)
    else:
        run_cmd(rec, "conda-env", [str(CONDA), "create", "-y", "-n", env_name, "python=3.11"], timeout=1800)
        run_cmd(rec, "install-vllm", [str(CONDA), "run", "-n", env_name, "python", "-m", "pip", "install", "vllm", "huggingface_hub"], timeout=3600)


def acquire_model(rec: Recorder, model_path: Path, run_dir: Path) -> Path:
    if not model_path.exists():
        raise FileNotFoundError(f"Qwen3-4B model path not found: {model_path}")
    target = run_dir / "model" / model_path.name
    if target.exists():
        rec.event("model-acquire", "skipped", f"Model run copy already exists: {target}")
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    # Hardlink copy keeps this run self-contained without duplicating 2.5GB of weights.
    run_cmd(rec, "model-acquire", ["cp", "-al", str(model_path), str(target)], timeout=600)
    return target


def wait_models(base_url: str, timeout: int = 240) -> dict[str, Any]:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/models", timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
            time.sleep(2)
    raise TimeoutError(last)


def chat_once(base_url: str, prompt: str, max_tokens: int = 96) -> tuple[dict[str, Any], float]:
    payload = {
        "model": "qwen3-4b-acceptance",
        "messages": [{"role": "user", "content": prompt + "\n/no_think"}],
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(f"{base_url}/chat/completions", data=json.dumps(payload).encode("utf-8"), method="POST", headers={"Content-Type": "application/json"})
    started = time.perf_counter()
    with urllib.request.urlopen(req, timeout=180) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data, time.perf_counter() - started


def benchmark(base_url: str, concurrency: int, requests: int, max_tokens: int) -> dict[str, Any]:
    prompts = [
        "Explain prefix cache in one short paragraph.",
        "Return JSON with fields ok and reason for a local model health check.",
        "Summarize why AWQ reduces memory usage.",
        "Give two safe benchmark acceptance checks.",
    ]
    latencies: list[float] = []
    output_tokens = 0
    errors: list[str] = []
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(chat_once, base_url, prompts[i % len(prompts)], max_tokens) for i in range(requests)]
        for future in as_completed(futures):
            try:
                data, latency = future.result()
                latencies.append(latency)
                output_tokens += int(data.get("usage", {}).get("completion_tokens", 0))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
    duration = time.perf_counter() - started
    sorted_lat = sorted(latencies)
    p50 = statistics.median(sorted_lat) if sorted_lat else None
    p95 = sorted_lat[max(0, int(len(sorted_lat) * 0.95) - 1)] if sorted_lat else None
    return {
        "requests": requests,
        "concurrency": concurrency,
        "success": len(latencies),
        "errors": errors[:5],
        "durationSec": round(duration, 3),
        "p50Sec": round(p50, 3) if p50 is not None else None,
        "p95Sec": round(p95, 3) if p95 is not None else None,
        "requestsPerSec": round(len(latencies) / duration, 3) if duration else 0,
        "outputTokens": output_tokens,
        "outputTokensPerSec": round(output_tokens / duration, 3) if duration else 0,
    }


def start_vllm(rec: Recorder, env_name: str, model_path: Path, port: int, cfg: dict[str, Any]) -> subprocess.Popen[str]:
    log_path = rec.run_dir / f"vllm-{cfg['name']}.log"
    cmd = [
        str(CONDA),
        "run",
        "-n",
        env_name,
        "python",
        "-m",
        "vllm.entrypoints.openai.api_server",
        "--model",
        str(model_path),
        "--served-model-name",
        "qwen3-4b-acceptance",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--gpu-memory-utilization",
        str(cfg["gpu_memory_utilization"]),
        "--max-model-len",
        str(cfg["max_model_len"]),
        "--max-num-seqs",
        str(cfg["max_num_seqs"]),
        "--enforce-eager",
        "--trust-remote-code",
    ]
    env = os.environ.copy()
    env["VLLM_USE_FLASHINFER_SAMPLER"] = "0"
    rec.event("start-vllm", "running", " ".join(cmd), config=cfg, log=str(log_path))
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(cmd, text=True, stdout=log, stderr=subprocess.STDOUT, env=env)
    return proc


def stop_process(rec: Recorder, proc: subprocess.Popen[str] | None, name: str) -> None:
    if not proc:
        return
    if proc.poll() is not None:
        rec.event("stop-vllm", "complete", f"{name} already exited", returnCode=proc.returncode)
        return
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    rec.event("stop-vllm", "complete", f"Stopped {name}", returnCode=proc.returncode)


def run_iteration(rec: Recorder, env_name: str, model_path: Path, port: int, cfg: dict[str, Any]) -> dict[str, Any]:
    base_url = f"http://127.0.0.1:{port}/v1"
    proc: subprocess.Popen[str] | None = None
    try:
        proc = start_vllm(rec, env_name, model_path, port, cfg)
        models = wait_models(base_url, timeout=260)
        rec.event("health-check", "complete", "/v1/models ready", config=cfg["name"], models=models)
        sample, sample_latency = chat_once(base_url, "Say 'deployment smoke ok' and one reason.", max_tokens=64)
        content = sample["choices"][0]["message"]["content"]
        rec.event("inference-smoke", "complete", content[:300], latencySec=round(sample_latency, 3))
        metrics = benchmark(base_url, cfg["benchmark_concurrency"], cfg["benchmark_requests"], cfg["benchmark_max_tokens"])
        rec.event("benchmark", "complete", f"{cfg['name']} benchmark complete", metrics=metrics)
        return {"config": cfg, "health": models, "sample": sample, "sampleLatencySec": sample_latency, "metrics": metrics, "status": "complete"}
    except Exception as exc:  # noqa: BLE001
        rec.event("iteration", "error", f"{cfg['name']} failed: {exc}")
        return {"config": cfg, "status": "error", "error": str(exc)}
    finally:
        stop_process(rec, proc, cfg["name"])
        time.sleep(8)


def build_configs() -> list[dict[str, Any]]:
    return [
        {"name": "baseline", "max_model_len": 4096, "max_num_seqs": 8, "gpu_memory_utilization": 0.70, "benchmark_concurrency": 2, "benchmark_requests": 8, "benchmark_max_tokens": 96, "policy": "Known-good baseline mirroring the existing local server."},
        {"name": "opt-loop-1-shorter-context", "max_model_len": 2048, "max_num_seqs": 8, "gpu_memory_utilization": 0.70, "benchmark_concurrency": 2, "benchmark_requests": 8, "benchmark_max_tokens": 96, "policy": "Reduce KV cache footprint to improve latency headroom."},
        {"name": "opt-loop-2-more-seqs", "max_model_len": 2048, "max_num_seqs": 12, "gpu_memory_utilization": 0.72, "benchmark_concurrency": 3, "benchmark_requests": 9, "benchmark_max_tokens": 96, "policy": "Increase sequence capacity and benchmark concurrency for throughput."},
        {"name": "opt-loop-3-short-output", "max_model_len": 2048, "max_num_seqs": 12, "gpu_memory_utilization": 0.72, "benchmark_concurrency": 3, "benchmark_requests": 9, "benchmark_max_tokens": 64, "policy": "Bound output tokens to reduce p95 latency while retaining concurrency."},
    ]


def write_acceptance(run_dir: Path, results: list[dict[str, Any]], env_name: str, port: int) -> None:
    completed = [r for r in results if r.get("status") == "complete"]
    best = None
    if completed:
        best = max(completed, key=lambda item: item["metrics"].get("outputTokensPerSec", 0))
    lines = [
        "# Qwen3-4B Local Deployment Acceptance",
        "",
        f"- Completed at: `{utc_now()}`",
        f"- Conda env: `{env_name}`",
        f"- Endpoint during iterations: `http://127.0.0.1:{port}/v1`",
        f"- Iterations completed: `{len(completed)}/4`",
        "",
        "## Benchmark Results",
        "",
        "| iteration | success | p50(s) | p95(s) | req/s | out tok/s | policy |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for item in results:
        cfg = item["config"]
        m = item.get("metrics", {})
        lines.append(f"| {cfg['name']} | {m.get('success', 0)} | {m.get('p50Sec')} | {m.get('p95Sec')} | {m.get('requestsPerSec')} | {m.get('outputTokensPerSec')} | {cfg['policy']} |")
    lines.extend(["", "## Best Iteration", ""])
    if best:
        lines.append(f"Best by output tokens/s: `{best['config']['name']}` with `{best['metrics']['outputTokensPerSec']}` output tok/s.")
    else:
        lines.append("No completed benchmark iteration.")
    lines.extend(["", "## Artifacts", "", "- `goal_prompt.md`", "- `agent_response.json` or `agent_response.raw.txt`", "- `events.jsonl`", "- `run.log`", "- `benchmark_results.json`", "- `vllm-*.log`"])
    (run_dir / "acceptance.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-path", default=str(DEFAULT_MODEL_PATH))
    parser.add_argument("--env-name", default=f"qwen3_4b_zero_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
    parser.add_argument("--source-env", default=DEFAULT_SOURCE_ENV)
    parser.add_argument("--port", type=int, default=8021)
    parser.add_argument("--run-root", default=str(PROJECT_DIR / "runs" / "qwen3-4b-zero-benchmark"))
    args = parser.parse_args()

    run_dir = Path(args.run_root) / datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    rec = Recorder(run_dir)
    rec.event("run", "started", "Qwen3-4B zero-to-benchmark acceptance started.", runDir=str(run_dir))

    goal = write_goal_prompt(run_dir, args)
    agent_plan = call_agent(rec, goal)
    rec.event("agent-plan", "recorded", "Agent plan stored.", hasError=bool(agent_plan.get("error")))

    prepare_env(rec, args.env_name, args.source_env)
    model_run_path = acquire_model(rec, Path(args.model_path).resolve(), run_dir)

    results = []
    for cfg in build_configs():
        rec.event("optimization-loop", "started", cfg["name"], policy=cfg["policy"])
        results.append(run_iteration(rec, args.env_name, model_run_path, args.port, cfg))
        (run_dir / "benchmark_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

    write_acceptance(run_dir, results, args.env_name, args.port)
    rec.event("run", "complete", "Acceptance run complete.", acceptance=str(run_dir / "acceptance.md"))
    print(json.dumps({"runDir": str(run_dir), "acceptance": str(run_dir / "acceptance.md"), "completed": sum(1 for r in results if r.get("status") == "complete")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
