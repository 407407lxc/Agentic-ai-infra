from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Literal
from uuid import uuid4


AgentModelProvider = Literal["disabled", "local_vllm", "openai_compatible", "cloud"]
AgentPromptTraceSink = Callable[[dict[str, Any]], None]
_agent_prompt_trace_sink: ContextVar[AgentPromptTraceSink | None] = ContextVar("agent_prompt_trace_sink", default=None)


@contextmanager
def agent_prompt_trace_sink(sink: AgentPromptTraceSink | None) -> Iterator[None]:
    token = _agent_prompt_trace_sink.set(sink)
    try:
        yield
    finally:
        _agent_prompt_trace_sink.reset(token)


def _emit_agent_prompt_trace(trace: dict[str, Any]) -> None:
    sink = _agent_prompt_trace_sink.get()
    if sink:
        sink(trace)


def _load_local_dotenv() -> None:
    if "pytest" in sys.modules:
        return
    env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip("'\"")
            if key == "AGENT_MODEL_NAME" and any(alias in os.environ for alias in ("DASHSCOPE_MODEL", "ALIYUN_MODEL", "DEEPSEEK_MODEL")):
                continue
            if key == "AGENT_MODEL_API_KEY" and any(alias in os.environ for alias in ("DASHSCOPE_API_KEY", "ALIYUN_API_KEY")):
                continue
            if key == "AGENT_MODEL_BASE_URL" and any(alias in os.environ for alias in ("DASHSCOPE_BASE_URL", "ALIYUN_BASE_URL")):
                continue
            if key and key not in os.environ:
                os.environ[key] = value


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
        _load_local_dotenv()
        raw_provider = os.getenv("AGENT_MODEL_PROVIDER", "").strip().lower()
        if not raw_provider and (os.getenv("DASHSCOPE_API_KEY") or os.getenv("ALIYUN_API_KEY")):
            raw_provider = "dashscope"
        provider = raw_provider or "disabled"
        aliases = {
            "none": "disabled",
            "off": "disabled",
            "openai": "openai_compatible",
            "dashscope": "openai_compatible",
            "aliyun": "openai_compatible",
            "bailian": "openai_compatible",
        }
        provider = aliases.get(provider, provider)
        if provider not in {"disabled", "local_vllm", "openai_compatible", "cloud"}:
            provider = "disabled"
        base_url = (
            os.getenv("AGENT_MODEL_BASE_URL")
            or os.getenv("DASHSCOPE_BASE_URL")
            or os.getenv("ALIYUN_BASE_URL")
            or ("https://dashscope.aliyuncs.com/compatible-mode/v1" if raw_provider in {"dashscope", "aliyun", "bailian"} else cls.base_url)
        )
        model = os.getenv("AGENT_MODEL_NAME") or os.getenv("DASHSCOPE_MODEL") or os.getenv("ALIYUN_MODEL") or os.getenv("DEEPSEEK_MODEL") or cls.model
        api_key = os.getenv("AGENT_MODEL_API_KEY") or os.getenv("DASHSCOPE_API_KEY") or os.getenv("ALIYUN_API_KEY") or None
        return cls(
            provider=provider,  # type: ignore[arg-type]
            base_url=base_url.rstrip("/"),
            model=model,
            api_key=api_key,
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
        system = (
            "You are an agent runtime sub-agent. Return exactly one valid JSON object. "
            "Do not include markdown, prose, hidden reasoning, or <think> tags. "
            "Do not execute tools yourself or claim direct side effects. The backend "
            "runtime is responsible for executing validated block actions. "
            "If uncertain, return a minimal JSON object that matches the required shape."
        )
        user = {
            "agent": agent,
            "task": task,
            "payload": payload,
            "requiredJsonShape": schema_hint,
            "responseRules": ["Return JSON only.", "Do not think step by step.", "Do not use markdown."],
        }
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"{json.dumps(user, ensure_ascii=False)}\n/no_think"},
        ]
        trace_base = {
            "id": f"agent-trace-{uuid4().hex[:10]}",
            "agent": agent,
            "task": task,
            "provider": self.settings.provider,
            "model": self.settings.model if self.enabled else None,
            "baseUrl": self.settings.base_url if self.enabled else None,
            "temperature": self.settings.temperature,
            "maxTokens": max_tokens or self.settings.max_tokens,
            "payload": payload,
            "schemaHint": schema_hint,
            "messages": messages,
        }
        if not self.supports_agent(agent):
            _emit_agent_prompt_trace(
                {
                    **trace_base,
                    "phase": "skipped",
                    "status": "skipped",
                    "reason": "agent model provider is disabled or this agent is outside AGENT_MODEL_AGENTS",
                }
            )
            return fallback or {}

        _emit_agent_prompt_trace({**trace_base, "phase": "request", "status": "running"})
        raw: str | None = None
        try:
            raw = self._chat(
                messages=messages,
                max_tokens=max_tokens,
            )
            self.last_error = None
            parsed = self._extract_json(raw)
            _emit_agent_prompt_trace(
                {
                    **trace_base,
                    "phase": "response",
                    "status": "complete",
                    "rawResponse": raw,
                    "parsedResponse": parsed,
                }
            )
            return parsed if isinstance(parsed, dict) else (fallback or {})
        except Exception as exc:  # noqa: BLE001 - agent model failure must not break deterministic runtime.
            self.last_error = str(exc)
            _emit_agent_prompt_trace(
                {
                    **trace_base,
                    "phase": "error",
                    "status": "error",
                    "error": str(exc),
                    "rawResponse": raw,
                }
            )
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
        if "dashscope.aliyuncs.com" in self.settings.base_url or self.settings.model.startswith("deepseek-v4"):
            data["enable_thinking"] = False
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
        response = self.responses.get(agent, fallback or {})
        _emit_agent_prompt_trace(
            {
                "id": f"agent-trace-{uuid4().hex[:10]}",
                "agent": agent,
                "task": task,
                "provider": self.settings.provider,
                "model": self.settings.model,
                "baseUrl": self.settings.base_url,
                "temperature": self.settings.temperature,
                "maxTokens": max_tokens or self.settings.max_tokens,
                "payload": payload,
                "schemaHint": schema_hint,
                "messages": [],
                "phase": "response",
                "status": "complete",
                "parsedResponse": response,
            }
        )
        return response
