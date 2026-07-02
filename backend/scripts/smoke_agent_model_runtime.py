#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def main() -> None:
    client = TestClient(app)
    health = client.get("/api/health").json()
    plan = client.post(
        "/api/workflows/plan",
        json={"prompt": "deploy local 7b with low vram", "branchId": "branch-agent-model", "forcedCaseId": "local-7b-low-vram"},
    ).json()
    block_id = plan["graph"]["blocks"][0]["id"]
    block_plan = client.get(f"/api/workflows/{plan['workflowId']}/blocks/{block_id}/plan").json()
    print(
        json.dumps(
            {
                "agentModel": health["agentModel"],
                "workflowId": plan["workflowId"],
                "reasoningTraceTail": plan["reasoningTrace"][-3:],
                "blockPlanId": block_plan["blockId"],
                "blockPlanAssumptionsTail": block_plan["assumptions"][-3:],
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
