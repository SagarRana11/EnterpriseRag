# Plan: Guardrails (GRD)

## Technical approach
Ports in `app/core/guardrails` (`InjectionClassifier`, `ToxicityChecker`, `RailsEngine`; `TextRedactor` exists). `guardrails` module wraps them in `GuardrailsService` with per-rail timeout and fail policy (BR-GRD-01). NeMo Colang config drives input/output flows; our checks run as NeMo custom actions. LLM self-check flows off by default (D-0114). Agent graph calls the service at three points: input (parallel with classify), after retrieval, while streaming. See [hld.md](hld.md).

## Affected modules
- `core/guardrails`: new ports + adapters (ProtectAI ONNX, Guardrails AI, NeMo).
- `guardrails`: service, schemas, rails config, actions, repository, models, api, telemetry.
- `agent`: graph hooks, `blocked` outcome, stream integration.
- `conversation`: read last N user turns (service seam; may already exist).
- `ingestion`: scanner uses classifier port.
- `auth`: cooldown hook on rate limiter.

## Architecture changes (ADR links)
None planned; NeMo use follows tech-stack. TBD if NeMo needs its own ADR after dependency check.

## Database changes
Alembic migration: `security_events` table (tenant_id indexed, created_at, rail, verdict, reason, refs JSONB, user_id, conversation_id, message_hash, excerpt).

## API / contract changes
- `GET /admin/security-events` (new).
- SSE outcome `blocked` (new value) and refusal message.

## Integration points
LLM port (NeMo custom provider, `RedactingLLM`), Prometheus, Grafana, Langfuse, auth rate limiter.

## Implementation sequence
B1: ports + classifier + service skeleton + events table/API. B2: agent integration (input, retrieval, output). B3: NeMo topic flow, conversational cooldown, ingestion switch, telemetry, live measurement.

## Testing strategy
Unit tests with fake adapters for each rail and fail policy; integration tests for events table/API; live sample run for AC-GRD-02/07.

## Risks and trade-offs
- NeMo dependency weight and pin conflicts (LangChain). Mitigation: check in task 001; fallback recorded as open question.
- Classifier false positives; threshold configurable.
- Image size / memory (D-0044).
- Deps need owner approval before install.
