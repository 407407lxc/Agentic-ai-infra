# Skill System

Agentic AI Infra uses a project-native skill system for block-local capabilities. It is not a global super-agent tool list. The global orchestrator owns graph scheduling, typed contracts, run state, loop policy, revisions, replay, and event flow. Each block-local runtime selects and applies skills inside its own planner/worker/verifier loop.

## Runtime Flow

```text
WorkflowBlockSpec
  -> Block Planner Agent
  -> SkillRegistry.select_for_block(block.type, adapter)
  -> BlockAgentPlan.skills / AgentStep.skillIds / AgentInstruction.skillId
  -> Worker Agent
  -> ToolAdapterRouter.route(..., skill_id=...)
  -> AdapterCall(skillId, skillName, skillSafety, simulated, requiresApproval)
  -> Critic / Verifier
  -> Repair if needed
  -> Artifact Reporter
  -> BlockResult
```

## Skill Contract

Each skill is defined by:

- `id`, `name`, `version`, `category`, `description`
- supported `blockTypes` and `adapters`
- logical `inputs`, `outputs`, and `parameterKeys`
- `tags`
- `instructionTemplate`
- `SkillSafetyPolicy`

`SkillSafetyPolicy` includes:

- `sideEffects`
- `requiresApproval`
- `simulatedByDefault`
- `approvalReason`

The first implementation keeps side-effect-capable skills simulated and approval-gated. Real shell, Python, Kubernetes, external API, filesystem, GPU, deployment, and cost actions must be explicitly enabled by future runtime policy.

## Built-In Skills

| Skill ID | Category | Primary Block |
| --- | --- | --- |
| `intent.parse.requirements` | planning | `intent-parser` |
| `environment.hardware.probe` | environment | `hardware-probe` |
| `model.select.catalog` | model | `model-selector` |
| `docs.search.online` | retrieval | `docs-retrieval` |
| `docs.fetch.url` | retrieval | `docs-retrieval` |
| `model.download.snapshot` | model | `model-download` |
| `model.validate.checkpoint` | model | `model-validate` |
| `model.convert.format` | model | `format-convert` |
| `model.optimize.quantization` | optimization | `quantize-optimize` |
| `runtime.select.inference` | runtime | `runtime-selector` |
| `service.deploy.endpoint` | deployment | `service-deploy` |
| `endpoint.health.openai` | validation | `health-check` |
| `inference.openai.chat` | inference | `inference-call`, `smoke-test`, `api-compat-test` |
| `benchmark.latency.measure` | benchmark | `latency-benchmark` |
| `benchmark.throughput.measure` | benchmark | `throughput-benchmark` |
| `quality.evaluate.regression` | evaluation | `quality-eval` |
| `loop.optimize.repair` | control | `optimize-loop` |
| `rollback.policy.apply` | control | `rollback-policy` |
| `human.approval.gate` | control | `human-approval` |
| `artifact.report.publish` | artifact | `final-report` |

## APIs

```text
GET /api/skills
GET /api/skills?blockType=model-download&adapter=python
GET /api/skills/{skillId}
GET /api/workflows/{workflowId}/blocks/{blockId}/skills
GET /api/workflows/{workflowId}/blocks/{blockId}/plan
```

The block plan endpoint returns selected skill IDs directly in `BlockAgentPlan.skills`, `AgentStep.skillIds`, and `AgentInstruction.skillId`.

## Extension Rules

Add new skills in `backend/app/skills.py` and keep them declarative. A skill should describe the capability and safety boundary, not embed imperative shell commands. The worker can route future real tool calls through adapters after policy approval, but the skill itself remains a typed contract.

When adding a new block type, add:

- the block definition in `backend/app/presets.py` and `src/data/presets.ts`
- a skill definition in `backend/app/skills.py`
- frontend type compatibility if the returned metadata changes
- tests covering skill selection, block plan annotation, adapter routing, and API serialization
