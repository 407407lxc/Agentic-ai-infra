#!/usr/bin/env python3
"""Smoke-test the backend flow used by the frontend.

Checks:
- plan API returns workflow graph, loops, and typed edge contracts
- run API executes the graph through the backend orchestrator
- block-local plan API returns Level 1/2/3-ish block plan details
- artifact API returns block artifacts
- WebSocket route replays execution events
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import app


BASE_URL = "http://127.0.0.1:8000"


def request_json(method: str, path: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def http_smoke() -> dict:
    health = request_json("GET", "/api/health")
    plan = request_json(
        "POST",
        "/api/workflows/plan",
        {
            "prompt": "deploy local 7b with low vram",
            "branchId": "branch-smoke",
            "forcedCaseId": "local-7b-low-vram",
        },
    )
    first_block_id = plan["graph"]["blocks"][0]["id"]
    block_plan = request_json("GET", f"/api/workflows/{plan['workflowId']}/blocks/{first_block_id}/plan")
    run = request_json(
        "POST",
        "/api/workflows/runs",
        {
            "workflowId": plan["workflowId"],
            "prompt": plan["planner"]["prompt"],
            "planner": plan["planner"],
            "graph": plan["graph"],
            "branchId": "branch-smoke",
            "adapterMode": "local",
        },
    )
    artifacts = request_json("GET", f"/api/workflows/runs/{run['runId']}/artifacts")
    return {
        "health": health["ok"],
        "workflowId": plan["workflowId"],
        "blocks": len(plan["graph"]["blocks"]),
        "edges": len(plan["graph"]["edges"]),
        "loops": len(plan["loops"]),
        "edgeContracts": len(plan["edgeContracts"]),
        "blockPlanId": block_plan["blockId"],
        "blockPlanSteps": len(block_plan["steps"]),
        "runId": run["runId"],
        "runStatus": run["status"],
        "eventStreamUrl": run["eventStreamUrl"],
        "artifacts": len(artifacts["artifacts"]),
    }


def websocket_smoke() -> dict:
    client = TestClient(app)
    plan = client.post(
        "/api/workflows/plan",
        json={"prompt": "throughput vllm", "branchId": "branch-ws", "forcedCaseId": "vllm-throughput"},
    ).json()
    run = client.post(
        "/api/workflows/runs",
        json={
            "workflowId": plan["workflowId"],
            "prompt": plan["planner"]["prompt"],
            "planner": plan["planner"],
            "graph": plan["graph"],
            "branchId": "branch-ws",
            "adapterMode": "local",
        },
    ).json()
    events = []
    with client.websocket_connect(f"/ws/workflows/runs/{run['runId']}/events") as websocket:
        while True:
            try:
                events.append(websocket.receive_json())
            except Exception:
                break
    return {
        "runId": run["runId"],
        "events": len(events),
        "firstEventKind": events[0]["kind"] if events else None,
        "lastEventKind": events[-1]["kind"] if events else None,
        "hasRetryEvent": any(event["kind"] == "retry" for event in events),
        "hasMetricEvent": any(event["kind"] == "metric" for event in events),
    }


def main() -> None:
    print(json.dumps({"http": http_smoke(), "websocket": websocket_smoke()}, indent=2))


if __name__ == "__main__":
    main()
