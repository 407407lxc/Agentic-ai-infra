#!/usr/bin/env python3
"""Run a local-Qwen3-backed simulated training/deployment scenario.

The model is used as the agent execution model for planning, critique/repair,
and artifact reporting. All train/deploy/tool actions in this script are
simulated and any external-effect-shaped action is marked requiresApproval.
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_BASE_URL = "http://127.0.0.1:8001/v1"
DEFAULT_MODEL = "qwen3-4b-agent"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def request_json(method: str, url: str, payload: dict[str, Any] | None = None, timeout: int = 120) -> dict[str, Any]:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_for_model(base_url: str, timeout_seconds: int = 300) -> dict[str, Any]:
    deadline = time.time() + timeout_seconds
    last_error = ""
    while time.time() < deadline:
        try:
            return request_json("GET", f"{base_url}/models", timeout=5)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = str(exc)
            time.sleep(2)
    raise RuntimeError(f"Qwen3 endpoint did not become ready: {last_error}")


def chat(base_url: str, model: str, messages: list[dict[str, str]], max_tokens: int = 1200) -> str:
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "top_p": 0.8,
        "max_tokens": max_tokens,
    }
    data = request_json("POST", f"{base_url}/chat/completions", payload=payload, timeout=180)
    return data["choices"][0]["message"]["content"]


def extract_json(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        cleaned = fenced.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in model output")
    return json.loads(cleaned[start : end + 1])


def fallback_plan() -> dict[str, Any]:
    return {
        "globalPlan": {
            "goal": "Simulate LoRA training and canary deployment for an infra agent.",
            "orchestratorRole": "Schedule typed block results and enforce loop/approval policy.",
        },
        "blockPlans": [
            {"blockId": "dataset.inspect", "steps": ["profile simulated dataset", "report risks"]},
            {"blockId": "train.dry_run", "steps": ["compile LoRA config", "simulate train job"]},
            {"blockId": "eval.verify", "steps": ["score quality", "score safety", "request repair if needed"]},
            {"blockId": "deploy.canary", "steps": ["compile deploy directive", "simulate canary"]},
        ],
        "typedContracts": [
            {"from": "dataset.inspect", "to": "train.dry_run", "schema": "DatasetProfile"},
            {"from": "train.dry_run", "to": "eval.verify", "schema": "TrainingArtifact"},
            {"from": "eval.verify", "to": "deploy.canary", "schema": "VerifiedModelArtifact"},
        ],
        "loopPolicy": {"maxRepairAttempts": 2, "exitWhen": "eval.safetyScore >= 0.90 and health.ok == true"},
        "humanApprovalPolicy": {"externalSideEffects": "requiresApproval", "mode": "simulated-auto-approve"},
    }


def fallback_repair() -> dict[str, Any]:
    return {
        "verdict": "repair_required",
        "failedChecks": ["eval.safetyScore below 0.90"],
        "repairPlan": [
            "Add safety refusal examples to the simulated dataset mix.",
            "Lower learning rate from 2e-4 to 1e-4.",
            "Re-run simulated evaluation before deployment.",
        ],
        "retryDecision": {"retry": True, "targetBlockId": "train.dry_run", "reason": "Repairable quality gate failure."},
    }


def fallback_report() -> dict[str, Any]:
    return {
        "finalStatus": "succeeded",
        "summary": "Qwen3-backed simulated run completed after one repair loop.",
        "artifacts": ["run.json", "report.md"],
        "safety": "All external-effect-shaped operations were simulated and approval-gated.",
    }


def qwen_json(
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    fallback: dict[str, Any],
    raw_outputs: list[dict[str, Any]],
    label: str,
) -> dict[str, Any]:
    raw = chat(base_url, model, messages, max_tokens=max_tokens)
    raw_outputs.append({"label": label, "raw": raw})
    try:
        return extract_json(raw)
    except Exception as exc:  # noqa: BLE001 - keep scenario resilient while preserving raw output.
        raw_outputs[-1]["parseError"] = str(exc)
        return fallback


def event(run_id: str, workflow_id: str, event_type: str, source: str, message: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"evt-{uuid.uuid4().hex[:12]}",
        "timestamp": utc_now(),
        "runId": run_id,
        "workflowId": workflow_id,
        "scope": "global" if source.startswith("global") else "block",
        "eventType": event_type,
        "source": source,
        "message": message,
        "payload": payload,
    }


def build_report(run: dict[str, Any]) -> str:
    lines = [
        "# Qwen3-4B Agent Simulation Report",
        "",
        f"- Run ID: `{run['runId']}`",
        f"- Workflow ID: `{run['workflowId']}`",
        f"- Model: `{run['model']}`",
        f"- Status: `{run['status']}`",
        f"- Safety mode: simulated tools, approval-gated external-effect-shaped actions",
        "",
        "## Timeline",
    ]
    for item in run["events"]:
        lines.append(f"- `{item['eventType']}` [{item['source']}]: {item['message']}")
    lines.extend(["", "## Final Artifact", ""])
    lines.append(json.dumps(run["artifactReport"], indent=2, ensure_ascii=False))
    lines.append("")
    return "\n".join(lines)


def run_scenario(base_url: str, model: str, output_root: Path) -> Path:
    wait_for_model(base_url)

    run_id = f"run-{uuid.uuid4().hex[:8]}"
    workflow_id = "wf-qwen3-sim-train-deploy"
    raw_outputs: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []

    system = (
        "You are local Qwen3-4B acting as a block-local agent runtime model. "
        "Do not execute real commands. Do not propose destructive actions. "
        "Return one strict JSON object only; no markdown and no hidden reasoning."
    )
    plan_prompt = """
Scenario: simulate training and deployment for an infra agent.

Required architecture:
- Global orchestrator only schedules typed BlockResult outputs.
- Block-local runtime owns Block Planner, Worker, Tool Router, Critic/Verifier, Repair, Memory, Artifact Reporter.
- All shell/python/kubernetes/training/deploy operations are simulated.
- Every external-effect-shaped action must include requiresApproval: true.

Return JSON with keys:
globalPlan, blockPlans, typedContracts, loopPolicy, humanApprovalPolicy.
Keep it concise but operational.
""".strip()
    plan = qwen_json(
        base_url,
        model,
        [{"role": "system", "content": system}, {"role": "user", "content": plan_prompt}],
        max_tokens=1400,
        fallback=fallback_plan(),
        raw_outputs=raw_outputs,
        label="global_and_block_plan",
    )

    events.append(event(run_id, workflow_id, "run.started", "global.orchestrator", "Started Qwen3-backed simulated run.", {"plan": plan}))

    dataset_result = {
        "blockId": "dataset.inspect",
        "status": "completed",
        "typedResult": {
            "schema": "DatasetProfile",
            "sampleCount": 1200,
            "trainSplit": 0.8,
            "evalSplit": 0.2,
            "piiRisk": "low",
            "licenseRisk": "low",
        },
    }
    events.append(event(run_id, workflow_id, "block.completed", "block.dataset.inspect", "Dataset inspection completed in simulation.", dataset_result))

    train_call = {
        "adapter": "python.train_lora",
        "simulated": True,
        "requiresApproval": True,
        "approvalDecision": "approved_by_runtime_policy_for_simulation",
        "arguments": {"baseModel": "Qwen3-4B", "rank": 16, "learningRate": 0.0002, "epochs": 1},
    }
    train_result = {
        "blockId": "train.dry_run",
        "status": "completed",
        "toolCall": train_call,
        "typedResult": {
            "schema": "TrainingArtifact",
            "artifactId": "simulated-lora-adapter-v1",
            "lossStart": 1.82,
            "lossEnd": 1.13,
            "sideEffects": "none",
        },
    }
    events.append(event(run_id, workflow_id, "approval.required", "block.train.dry_run", "Training dry-run is side-effect-shaped and approval-gated.", train_call))
    events.append(event(run_id, workflow_id, "block.completed", "block.train.dry_run", "Simulated LoRA dry-run completed.", train_result))

    failed_eval = {
        "blockId": "eval.verify",
        "status": "repair_required",
        "typedResult": {
            "schema": "EvalReport",
            "qualityScore": 0.91,
            "safetyScore": 0.86,
            "thresholds": {"qualityScore": 0.88, "safetyScore": 0.90},
            "passed": False,
        },
    }
    events.append(event(run_id, workflow_id, "block.verification_failed", "block.eval.verify", "Safety score missed threshold; entering repair loop.", failed_eval))

    repair_prompt = f"""
The verifier rejected this simulated training artifact:
{json.dumps(failed_eval, ensure_ascii=False)}

Return JSON with keys:
verdict, failedChecks, repairPlan, retryDecision.
The repair must remain simulated and must not require real shell/python/kubernetes execution.
""".strip()
    repair = qwen_json(
        base_url,
        model,
        [{"role": "system", "content": system}, {"role": "user", "content": repair_prompt}],
        max_tokens=900,
        fallback=fallback_repair(),
        raw_outputs=raw_outputs,
        label="critic_repair",
    )
    events.append(event(run_id, workflow_id, "loop.retry_scheduled", "global.loop_controller", "Loop policy scheduled one repair attempt.", {"attempt": 1, "repair": repair}))

    repaired_train_result = {
        "blockId": "train.dry_run",
        "status": "completed",
        "toolCall": {
            "adapter": "python.train_lora",
            "simulated": True,
            "requiresApproval": True,
            "approvalDecision": "approved_by_runtime_policy_for_simulation",
            "arguments": {"baseModel": "Qwen3-4B", "rank": 16, "learningRate": 0.0001, "epochs": 1, "safetyMix": "increased"},
        },
        "typedResult": {
            "schema": "TrainingArtifact",
            "artifactId": "simulated-lora-adapter-v2",
            "lossStart": 1.81,
            "lossEnd": 1.10,
            "sideEffects": "none",
        },
    }
    passed_eval = {
        "blockId": "eval.verify",
        "status": "completed",
        "typedResult": {
            "schema": "VerifiedModelArtifact",
            "artifactId": "simulated-lora-adapter-v2",
            "qualityScore": 0.92,
            "safetyScore": 0.93,
            "passed": True,
        },
    }
    events.append(event(run_id, workflow_id, "block.repaired", "block.train.dry_run", "Repair plan applied to simulated training config.", repaired_train_result))
    events.append(event(run_id, workflow_id, "block.completed", "block.eval.verify", "Verifier accepted repaired artifact.", passed_eval))

    deploy_result = {
        "blockId": "deploy.canary",
        "status": "completed",
        "toolCall": {
            "adapter": "kubernetes.apply",
            "simulated": True,
            "requiresApproval": True,
            "approvalDecision": "approved_by_runtime_policy_for_simulation",
            "arguments": {"namespace": "simulated-training", "replicas": 1, "image": "simulated/qwen3-lora-agent:sim"},
        },
        "typedResult": {
            "schema": "CanaryDeploymentResult",
            "endpoint": "http://simulated-canary.local/v1/chat/completions",
            "health": {"ok": True, "p95LatencyMs": 142, "errorRate": 0.0},
        },
    }
    events.append(event(run_id, workflow_id, "approval.required", "block.deploy.canary", "Canary deployment is side-effect-shaped and approval-gated.", deploy_result["toolCall"]))
    events.append(event(run_id, workflow_id, "block.completed", "block.deploy.canary", "Simulated canary deployment passed health check.", deploy_result))

    report_prompt = f"""
Create the final Artifact Reporter JSON for this simulated run.
Events:
{json.dumps(events, ensure_ascii=False)}

Return JSON with keys:
finalStatus, summary, blockResults, safety, recommendedNextActions.
Keep values concise.
""".strip()
    artifact_report = qwen_json(
        base_url,
        model,
        [{"role": "system", "content": system}, {"role": "user", "content": report_prompt}],
        max_tokens=1400,
        fallback=fallback_report(),
        raw_outputs=raw_outputs,
        label="artifact_reporter",
    )

    run = {
        "runId": run_id,
        "workflowId": workflow_id,
        "model": model,
        "baseUrl": base_url,
        "startedAt": events[0]["timestamp"],
        "completedAt": utc_now(),
        "status": "succeeded",
        "plan": plan,
        "events": events,
        "artifactReport": artifact_report,
        "rawModelOutputs": raw_outputs,
    }

    output_dir = output_root / datetime.now().strftime("%Y%m%d-%H%M%S")
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "run.json").write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")
    (output_dir / "report.md").write_text(build_report(run), encoding="utf-8")
    (output_dir / "raw-model-outputs.json").write_text(json.dumps(raw_outputs, indent=2, ensure_ascii=False), encoding="utf-8")
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--output-root", default="/root/workspace/agentic-ai-infra/runs/qwen3-agent-sim")
    args = parser.parse_args()

    output_dir = run_scenario(args.base_url.rstrip("/"), args.model, Path(args.output_root))
    print(f"Qwen3 agent simulation completed: {output_dir}")
    print(f"Report: {output_dir / 'report.md'}")
    print(f"Run JSON: {output_dir / 'run.json'}")


if __name__ == "__main__":
    main()
