import json

from fastapi.testclient import TestClient

from app.block_runtime import BlockLocalAgentRuntime
from app.event_bus import EventBus
from app.main import app, event_bus, retrieval_service, store
from app.models import BlockInput, BlockResult, PlanWorkflowRequest, RetrievalRequest, RunCreateRequest
from app.orchestrator import GlobalWorkflowOrchestrator
from app.planner import GlobalPlannerAgent
from app.retrieval import OnlineRetrievalService
from app.store import InMemoryStore


DOC_HTML = b"""
<html>
  <head><title>vLLM Installation</title></head>
  <body>
    <h1>Install vLLM</h1>
    <pre>pip install vllm</pre>
    <pre>vllm serve Qwen/Qwen3-4B --dtype auto --max-model-len 8192</pre>
    <p>CUDA 12.4 and PyTorch compatible wheels are recommended for GPU serving.</p>
    <pre>curl http://127.0.0.1:8000/v1/models</pre>
  </body>
</html>
"""

PYPI_VLLM_011_JSON = json.dumps(
    {
        "info": {
            "name": "vllm",
            "version": "0.11.0",
            "requires_python": ">=3.9",
            "requires_dist": [
                "requests>=2.26.0",
                "transformers>=4.55.2",
                "tokenizers>=0.21.1",
                "fastapi[standard]>=0.115.0",
                "openai>=1.99.1",
                "pydantic>=2.11.7",
                "lm-format-enforcer==0.11.3",
                'llguidance<0.8.0,>=0.7.11; platform_machine == "x86_64"',
            ],
        }
    }
).encode("utf-8")


def setup_function():
    store.clear()
    event_bus.clear()
    retrieval_service.clear()


def test_retrieval_service_fetches_and_remembers_key_instructions(monkeypatch):
    service = OnlineRetrievalService()
    monkeypatch.setattr(service, "_fetch_bytes", lambda url, max_bytes, timeout: (url, DOC_HTML))

    response = service.retrieve(
        RetrievalRequest(
            query="vLLM installation CUDA PyTorch serving OpenAI API",
            url="https://docs.vllm.ai/en/latest/getting_started/installation.html",
            workflowId="wf-retrieval",
            blockId="docs-retrieval",
        )
    )

    assert response.online is True
    assert response.memoryItem is not None
    assert any("pip install vllm" in item.text for item in response.keyInstructions)
    assert any("vllm serve" in item.text for item in response.keyInstructions)

    memory = service.compact_context_memory(workflow_id="wf-retrieval", run_id="run-retrieval")
    assert "pip install vllm" in " ".join(memory[0]["keyInstructions"])


def test_retrieval_searches_vllm_011_pypi_dependencies_and_versions(monkeypatch):
    service = OnlineRetrievalService()

    def fake_fetch(url: str, max_bytes: int, timeout: int):
        assert "pypi.org/pypi/vllm/0.11.0/json" in url
        return url, PYPI_VLLM_011_JSON

    monkeypatch.setattr(service, "_fetch_bytes", fake_fetch)
    response = service.retrieve(
        RetrievalRequest(
            query="vllm 0.11 installation dependencies versions",
            workflowId="wf-vllm-011",
            blockId="docs-retrieval",
            maxResults=1,
        )
    )

    requirements = {item.name.lower(): item for item in response.packageRequirements}

    assert response.online is True
    assert response.sources[0].url == "https://pypi.org/pypi/vllm/0.11.0/json"
    assert requirements["transformers"].specifier == ">=4.55.2"
    assert requirements["tokenizers"].specifier == ">=0.21.1"
    assert requirements["fastapi"].extras == ["standard"]
    assert requirements["fastapi"].specifier == ">=0.115.0"
    assert requirements["openai"].specifier == ">=1.99.1"
    assert requirements["lm-format-enforcer"].specifier == "==0.11.3"
    assert requirements["llguidance"].specifier == "<0.8.0,>=0.7.11"
    assert requirements["llguidance"].marker == 'platform_machine == "x86_64"'
    assert response.memoryItem is not None
    assert response.memoryItem.packageRequirements


def test_docs_retrieval_block_uses_online_tool_and_writes_memory(monkeypatch):
    service = OnlineRetrievalService()
    monkeypatch.setattr(service, "_fetch_bytes", lambda url, max_bytes, timeout: (url, DOC_HTML))
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="throughput vllm", forcedCaseId="vllm-throughput"))
    block = next(item for item in planned.graph.blocks if item.id == "docs-retrieval")
    block.params = {
        **(block.params or {}),
        "url": "https://docs.vllm.ai/en/latest/getting_started/installation.html",
    }

    result = BlockLocalAgentRuntime(retrieval_service=service).execute(
        BlockInput(
            workflowId=planned.workflowId,
            runId="run-docs",
            block=block,
            globalConstraints={"failureBlockId": planned.graph.failureBlockId, "retryStrategy": planned.graph.retryStrategy},
        ),
        planned.planner.title,
    )

    assert result.status == "complete"
    assert result.outputs["retrieval"]["online"] is True
    assert result.outputs["adapterCall"]["adapter"] == "web"
    assert result.metrics["onlineSources"] == 1
    assert service.list_memory(workflow_id=planned.workflowId, run_id="run-docs")


def test_retrieval_api_records_memory(monkeypatch):
    monkeypatch.setattr(retrieval_service, "_fetch_bytes", lambda url, max_bytes, timeout: (url, DOC_HTML))
    client = TestClient(app)

    response = client.post(
        "/api/retrieval/query",
        json={
            "query": "vLLM install",
            "url": "https://docs.vllm.ai/en/latest/getting_started/installation.html",
            "workflowId": "wf-api",
            "blockId": "docs-retrieval",
        },
    )
    assert response.status_code == 200
    assert response.json()["memoryItem"]["workflowId"] == "wf-api"

    memory = client.get("/api/retrieval/memory", params={"workflowId": "wf-api"})
    assert memory.status_code == 200
    assert memory.json()["memory"][0]["keyInstructions"]


class CapturingRuntime:
    agent_model = None

    def __init__(self) -> None:
        self.inputs: list[BlockInput] = []

    def execute(self, input_: BlockInput, planner_title: str) -> BlockResult:
        self.inputs.append(input_)
        return BlockResult(
            blockId=input_.block.id,
            status="complete",
            outputs={"ok": True},
            artifacts=[],
            metrics={},
            errors=[],
            patches=[],
            nextHints=[],
        )


def test_orchestrator_injects_retrieval_memory_into_block_context(monkeypatch):
    service = OnlineRetrievalService()
    monkeypatch.setattr(service, "_fetch_bytes", lambda url, max_bytes, timeout: (url, DOC_HTML))
    planned = GlobalPlannerAgent().plan(PlanWorkflowRequest(prompt="throughput vllm", forcedCaseId="vllm-throughput"))
    service.retrieve(
        RetrievalRequest(
            query="vLLM install",
            url="https://docs.vllm.ai/en/latest/getting_started/installation.html",
            workflowId=planned.workflowId,
        )
    )
    runtime = CapturingRuntime()
    orchestrator = GlobalWorkflowOrchestrator(InMemoryStore(), EventBus(), block_runtime=runtime, retrieval_service=service)

    orchestrator.create_run(RunCreateRequest(workflowId=planned.workflowId, planner=planned.planner, graph=planned.graph))

    assert runtime.inputs
    assert runtime.inputs[0].globalConstraints["retrievalMemory"]
    assert "pip install vllm" in " ".join(runtime.inputs[0].globalConstraints["retrievalMemory"][0]["keyInstructions"])
