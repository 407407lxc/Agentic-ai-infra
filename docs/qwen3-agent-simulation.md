# Local Qwen3-4B Agent Simulation

This project can run a local Qwen3-4B model as the agent execution model for a simulated training and deployment scenario.

The model performs planning, critic/verifier repair guidance, and artifact reporting. Training, shell, Python, Kubernetes, and deployment actions remain simulated. Any action shaped like an external side effect is marked `requiresApproval: true` and approved only through the runtime policy used for this simulation.

## WSL Commands

```bash
cd /root/workspace/agentic-ai-infra
./scripts/start-qwen3-vllm.sh
/root/miniconda3/envs/qwen3_lora_vllm_agent/bin/python backend/scripts/run_qwen3_agent_scenario.py
```

To use the same local Qwen3 endpoint inside the FastAPI agent runtime, restart the backend with:

```bash
cd /root/workspace/agentic-ai-infra
export AGENT_MODEL_PROVIDER=local_vllm
export AGENT_MODEL_BASE_URL=http://127.0.0.1:8001/v1
export AGENT_MODEL_NAME=qwen3-4b-agent
export AGENT_MODEL_AGENTS=global_planner,block_planner,critic,repair,directive_compiler
bash scripts/start-wsl.sh
```

For a cloud OpenAI-compatible endpoint, use:

```bash
export AGENT_MODEL_PROVIDER=openai_compatible
export AGENT_MODEL_BASE_URL=https://your-provider.example/v1
export AGENT_MODEL_NAME=your-model-name
export AGENT_MODEL_API_KEY=your-api-key
```

The default model path is:

```text
/root/workspace/DFlashQuant/models/qwen3_4b_awq_hf
```

The default OpenAI-compatible endpoint is:

```text
http://127.0.0.1:8001/v1
```

## Artifacts

Each run writes artifacts under:

```text
/root/workspace/agentic-ai-infra/runs/qwen3-agent-sim/<timestamp>/
```

Files:

- `run.json`: full structured run record, events, block results, and raw model outputs.
- `report.md`: readable artifact reporter output.
- `raw-model-outputs.json`: raw Qwen3 planner, repair, and reporter responses.

## Stop Model Server

```bash
cd /root/workspace/agentic-ai-infra
./scripts/stop-qwen3-vllm.sh
```

## Notes

The startup script sets `VLLM_USE_FLASHINFER_SAMPLER=0` by default. On this machine the AWQ model can load, but FlashInfer sampling tries to JIT compile CUDA code and requires `nvcc`; the native sampler path avoids that requirement.
