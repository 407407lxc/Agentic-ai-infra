from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Literal


AgentModelProvider = Literal["disabled", "local_vllm", "openai_compatible", "cloud"]


@dataclass(frozen=True)
class AgentModelSettings:
    provider: AgentModelProvider = "disabled"
    base_url: str = "http://127.0.0.1:8001/v1"
    model: str = "qwen3-4b-agent"
    api_key: str | None = None
    timeout_seconds: float = 60.0
    temperature: float = 0.2
    max_tokens: int = 900
    agent_scope: tuple[str, ...] = ("all",)
    allow_critic_failures: bool = False

    @classmethod
    def from_env(cls) -> "AgentModelSettings":
        provider = os.getenv("AGENT_MODEL_PROVIDER", "disabled").strip().lower() or "disabled"
        aliases = {"none": "disabled", "off": "disabled", "openai": "openai_compatible"}
        provider = aliases.get(provider, provider)
        if provider not in {"disabled", "local_vllm", "openai_compatible", "cloud"}:
            provider = "disabled"
        return cls(
            provider=provider,  # type: ignore[arg-type]
            base_url=os.getenv("AGENT_MODEL_BASE_URL", cls.base_url).rstrip("/"),
            model=os.getenv("AGENT_MODEL_NAME", cls.model),
            api_key=os.getenv("AGENT_MODEL_API_KEY") or None,
            timeout_seconds=float(os.getenv("AGENT_MODEL_TIMEOUT_SECONDS", str(cls.timeout_seconds))),
            temperature=float(os.getenv("AGENT_MODEL_TEMPERATURE", str(cls.temperature))),
            max_tokens=int(os.getenv("AGENT_MODEL_MAX_TOKENS", str(cls.max_tokens))),
            agent_scope=tuple(item.strip() for item in os.getenv("AGENT_MODEL_AGENTS", "all").split(",") if item.strip()),
            allow_critic_failures=os.getenv("AGENT_MODEL_ALLOW_CRITIC_FAILURES", "false").strip().lower() in {"1", "true", "yes", "on"},
        )

    @property
    def enabled(self) -> bool:
        return self.provider != "disabled"

    def public_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "baseUrl": self.base_url if self.enabled else None,
            "model": self.model if self.enabled else None,
            "enabled": self.enabled,
            "agents": list(self.agent_scope) if self.enabled else [],
            "allowCriticFailures": self.allow_critic_failures if self.enabled else False,
        }


class AgentModelClient:
    """OpenAI-compatible chat client for optional agent model calls.

    The caller owns all policy, validation, tool routing, and fallback behavior.
    This client only turns a structured request into a JSON object when enabled.
    """

    def __init__(self, settings: AgentModelSettings | None = None) -> None:
        self.settings = settings or AgentModelSettings.from_env()
        self.last_error: str | None = None

    @classmethod
    def from_env(cls) -> "AgentModelClient":
        return cls(AgentModelSettings.from_env())

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    def metadata(self, *, used: bool | None = None) -> dict[str, Any]:
        return {
            **self.settings.public_dict(),
            "used": self.enabled if used is None else used,
            "lastError": self.last_error,
        }

    def supports_agent(self, agent: str) -> bool:
        return self.enabled and ("all" in self.settings.agent_scope or agent in self.settings.agent_scope)

    def chat_json(
        self,
        *,
        agent: str,
        task: str,
        payload: dict[str, Any],
        schema_hint: dict[str, Any],
        fallback: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        if not self.supports_agent(agent):
            return fallback or {}

        system = (
            "You are an agent runtime sub-agent. Return exactly one valid JSON object. "
            "Do not include markdown, prose, hidden reasoning, or <think> tags. "
            "Do not execute tools or claim real side effects. External-effect-shaped "
            "actions must stay simulated and approval-gated by the runtime. "
            "If uncertain, return a minimal JSON object that matches the required shape."
        )
        user = {
            "agent": agent,
            "task": task,
            "payload": payload,
            "requiredJsonShape": schema_hint,
            "responseRules": ["Return JSON only.", "Do not think step by step.", "Do not use markdown."],
        }
        try:
            raw = self._chat(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": f"{json.dumps(user, ensure_ascii=False)}\n/no_think"},
                ],
                max_tokens=max_tokens,
            )
            self.last_error = None
            parsed = self._extract_json(raw)
            return parsed if isinstance(parsed, dict) else (fallback or {})
        except Exception as exc:  # noqa: BLE001 - agent model failure must not break deterministic runtime.
            self.last_error = str(exc)
            return fallback or {}

    def _chat(self, *, messages: list[dict[str, str]], max_tokens: int | None = None) -> str:
        headers = {"Content-Type": "application/json"}
        if self.settings.api_key:
            headers["Authorization"] = f"Bearer {self.settings.api_key}"
        data = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": self.settings.temperature,
            "max_tokens": max_tokens or self.settings.max_tokens,
        }
        request = urllib.request.Request(
            f"{self.settings.base_url}/chat/completions",
            data=json.dumps(data).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.settings.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"agent model HTTP {exc.code}: {body[:400]}") from exc
        return payload["choices"][0]["message"]["content"]

    def _extract_json(self, raw: str) -> Any:
        cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
        fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL | re.IGNORECASE)
        if fenced:
            cleaned = fenced.group(1).strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ValueError("agent model response did not contain a JSON object")
        return json.loads(cleaned[start : end + 1])


class StaticAgentModelClient(AgentModelClient):
    """Test helper and scripted provider for deterministic model-call coverage."""

    def __init__(self, responses: dict[str, dict[str, Any]] | None = None) -> None:
        super().__init__(AgentModelSettings(provider="openai_compatible", base_url="memory://agent-model", model="static-test-model"))
        self.responses = responses or {}
        self.calls: list[dict[str, Any]] = []

    def chat_json(
        self,
        *,
        agent: str,
        task: str,
        payload: dict[str, Any],
        schema_hint: dict[str, Any],
        fallback: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append({"agent": agent, "task": task, "payload": payload, "schemaHint": schema_hint, "maxTokens": max_tokens})
        return self.responses.get(agent, fallback or {})
