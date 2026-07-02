#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.llm_provider import AgentModelClient  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", action="store_true")
    args = parser.parse_args()
    client = AgentModelClient.from_env()
    if args.raw:
        raw = client._chat(  # noqa: SLF001 - diagnostic script.
            messages=[
                {"role": "system", "content": "Return exactly one JSON object. No markdown. No prose. No <think> tags."},
                {"role": "user", "content": "{\"ok\": true, \"summary\": [\"provider check\"]}"},
            ],
            max_tokens=256,
        )
        print(raw)
        return
    result = client.chat_json(
        agent="global_planner",
        task="Return a tiny provider health check JSON object.",
        payload={"ping": True},
        schema_hint={"ok": "boolean", "summary": ["string"]},
        fallback={"ok": False, "summary": ["provider disabled or unavailable"]},
        max_tokens=160,
    )
    print(json.dumps({"agentModel": client.metadata(used=client.enabled), "result": result}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
