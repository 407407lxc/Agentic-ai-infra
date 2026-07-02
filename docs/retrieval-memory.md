# Online Retrieval And Memory

Agentic AI Infra includes a block-local online retrieval capability for current infrastructure setup knowledge. It is used for tasks such as resolving current vLLM installation, CUDA/PyTorch compatibility, serving commands, health checks, and benchmark setup.

## Boundary

Retrieval is not a global super-agent behavior. The global orchestrator schedules a `docs-retrieval` block and injects compact retrieval memory into later blocks. The block-local runtime owns the online retrieval tool call.

```text
docs-retrieval block
  -> Worker Agent
  -> OnlineRetrievalService
  -> public source search/fetch
  -> key instruction extraction
  -> RetrievalMemoryItem
  -> later BlockInput.globalConstraints.retrievalMemory
```

## APIs

```text
POST /api/retrieval/query
GET /api/retrieval/memory
GET /api/workflows/{workflowId}/retrieval-memory
```

Example request:

```json
{
  "query": "vLLM installation CUDA PyTorch serving OpenAI API",
  "workflowId": "vllm-throughput",
  "blockId": "docs-retrieval",
  "maxResults": 4,
  "maxBytes": 60000,
  "remember": true
}
```

Known URL fetch is also supported:

```json
{
  "query": "vLLM installation",
  "url": "https://raw.githubusercontent.com/vllm-project/vllm/main/README.md",
  "workflowId": "vllm-throughput",
  "blockId": "docs-retrieval"
}
```

## Memory Shape

Each retrieval memory item stores:

- query and purpose
- workflow/run/block scope
- fetched source URLs and snippets
- extracted key instructions such as `pip install`, `vllm serve`, `python -m vllm`, `curl`, CUDA/PyTorch compatibility notes, and warnings

The orchestrator injects a compact form into future block context:

```json
{
  "retrievalMemory": [
    {
      "query": "vLLM installation CUDA PyTorch serving OpenAI API",
      "sources": ["https://raw.githubusercontent.com/vllm-project/vllm/main/README.md"],
      "keyInstructions": ["uv pip install vllm"]
    }
  ]
}
```

## Safety

The retrieval subsystem only performs bounded public HTTP(S) reads. It rejects localhost and private-network URLs, limits downloaded bytes, records warnings for failed sources, and does not execute commands. Package installs, shell, Python, Kubernetes, filesystem writes, deployment, and model downloads remain separate adapter actions and stay simulated or approval-gated by runtime policy.

## Current Providers

- source-catalog fallback for vLLM and PyTorch-related queries
- direct public URL fetch
- generic DuckDuckGo HTML search when no known source catalog matches and the network allows it

Future providers can be added behind the same service interface: official docs APIs, GitHub code search, PyPI metadata ranking, vector memory, and durable storage.
