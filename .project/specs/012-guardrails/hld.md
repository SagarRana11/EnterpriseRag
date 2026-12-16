# HLD: Guardrails (GRD)

Spec: [spec.md](spec.md) (Approved, D-0115) · Plan: [plan.md](plan.md) · Diagram: [hld.html](hld.html)
Roadmap step 9. Interview answers: D-0113, D-0114.

## Concept
Every chat turn passes through rails before and after the agent. Input rails stop prompt injection, jailbreaks (also split across the last 3 user turns) and denied topics. Retrieval rails drop retrieved chunks that carry injected instructions. Output rails mask leaked PII, block toxic answers and block answers that echo the system prompt. Reliability rails decide what happens when a rail itself fails: security rails (PI, PII) fail closed, quality rails (toxicity, topic) fail open. A block returns a fixed refusal (SSE outcome `blocked`) and writes a security event an Admin can list.

## Architecture
- **Module `guardrails`** (exists as empty skeleton). Public seam `service.py` (`GuardrailsService`: `check_input`, `check_chunks`, `check_output_chunk`, `check_output_final`) and `schemas.py` (`RailVerdict`, `SecurityEvent`). Internal: `rails` (NeMo config + Colang flows), `actions` (NeMo custom actions wrapping our checks), `repository` + `models` (`security_events` table), `api` (Admin list), `telemetry`.
- **Ports and adapters** (C-ARCH-3), in `app/core/guardrails`:
  - `InjectionClassifier` → ProtectAI `deberta-v3-base-prompt-injection-v2` (ONNX, CPU), heuristic rules kept as a cheap first pass. Ingestion's scanner switches to this port (note in `ingestion/scanners.py`).
  - `TextRedactor` → Presidio (exists, D-0051 types).
  - `ToxicityChecker` → Guardrails AI toxic-language validator (local).
  - `RailsEngine` → NeMo Guardrails; its LLM is the agent `LLM` port through a NeMo custom provider (Ollama default, OpenAI by env, `RedactingLLM` still wraps external calls).
- **Agent integration**: agent calls `guardrails.service` only. Input rails run in parallel with classify+rewrite; chunks are checked after retrieval, before prompt build; output is checked per sentence while streaming, then once at the end.
- **Conversation**: the multi-turn window reads the last 3 user turns via `conversation.service`. Repeated blocks per user feed the existing rate limiter as a cooldown.
- No new jobs or sweeps.

## Data flow
1. User turn → `check_input(text, last_turns)`: heuristics → PI classifier (turn and 3-turn window) → NeMo input flow (topic denylist). Block → refusal + event; turn stops.
2. Agent retrieves → `check_chunks(chunks)` → flagged chunks dropped, one event per chunk (doc, version, chunk id) for Admin review.
3. Agent streams → `check_output_chunk` per sentence: PII masked in place, toxicity or system-prompt echo stops the stream and replaces it with the refusal.
4. Storage: Postgres `security_events` (tenant_id, user_id, conversation_id, rail, verdict, reason, refs, created_at; no raw prompt text, only a hash and redacted excerpt). Prometheus `guardrail_checks_total{rail,verdict}`, latency histogram; Langfuse span per rail.
5. Admin: `GET /admin/security-events` (filter by rail, user, date) and a Grafana "Guardrails" panel.

## Key decisions
- NeMo Colang rails are the orchestrator (owner choice, per tech-stack), our classifiers run as NeMo actions.
- Retrieval injection drops the chunk; it does not quarantine the document.
- Groundedness check is out of scope (owner excluded it).
- Rejected: own engine without NeMo (owner chose NeMo); buffered output (breaks streaming).

## Risks and open questions
- **NeMo LLM self-check vs the 300 ms input budget**: one LLM call on local Ollama takes seconds (D-0111 saw ~25 s judge calls). Proposal: input path uses only Colang flows + local classifiers as actions; LLM self-check flows off by default. TBD - Requires confirmation.
- NeMo dependency size and version pinning (Python 3.x, LangChain pulls); image size and worker memory vs the 10 GiB Compose limit (D-0044).
- deberta-v3 false positives on technical questions; threshold TBD after measuring on a sample.
- Guardrails AI hub validators need network on install; must be baked into the image.
- Sentence-level streaming check adds delay to first token of each sentence; measure.
