# HLD: Agent and conversation (roadmap step 8)

Specs: [008 Agent L1 + conversation](spec.md) (this folder), 009 Agent L2 (planned after 008). Decisions: D-0100. Diagram: [hld.html](hld.html).

## Concept
A user opens a conversation and sends messages. Each turn the agent classifies intent, and for knowledge questions retrieves evidence through the existing retrieval `search`, then streams a grounded answer over SSE (the LLM's `[n]` markers are stripped; citations stay in the backend for Admin and observability, D-0101), emitting step events as it goes. Recent turns plus a rolling summary give follow-ups their context. Spec 009 later adds query enhancement and the L2 loop (plan, decompose, evaluate evidence, self-correct ≤2) as extra graph nodes on the same seams.

## Architecture
- `app/core/ai/llm.py` (new): `LLM` port (`complete`, `complete_json` with a Pydantic schema, `stream`), `OllamaLLM` (OpenAI-compatible API, default) and `OpenAILLM` adapters by `LLM_PROVIDER`; fake + contract suite.
- `agent` module: LangGraph graph `classify → (smalltalk | decline | rewrite → retrieve → answer)`. Public seam `agent.service.run_turn(TurnInput) -> AsyncIterator[AgentEvent]`. Reads retrieval only via `retrieval.service` (C-ARCH-1). No storage of its own in 008.
- `conversation` module: owns `conversations`, `messages` (tenant_id, user_id, role, content, intent, outcome, citations JSONB, step trace id) and `summary` on the conversation; memory builder (last 6 turns + summary, summary refresh over ~2k tokens); HTTP routes + SSE; calls `agent.service.run_turn`.
- PII: when `LLM_PROVIDER=openai`, user text and context pass the `core/guardrails` redactor before the call (fail closed); local provider skips it.

## Data flow
`POST /conversations/{id}/messages` → auth (any role, own conversation) → load memory → `run_turn` → classify (structured) → small talk: direct reply | out-of-scope: fixed decline | knowledge/follow-up: rewrite to standalone query → `retrieval.search` (top 8) → answer prompt with numbered context → stream tokens → structured tail: outcome + cited numbers → SSE `done`. Persistence is backend-only: user message saved on receipt, assistant message (text, intent, outcome, citations) when the stream ends (`interrupted` on disconnect), then summary refresh. Citations also go to the Langfuse trace; Admin reads them through an Admin-only route. Retrieval down → fixed "temporarily unable to search documents" message, outcome `retrieval_unavailable`.

## Key decisions / alternatives rejected
- Two specs, one HLD (vs one large spec).
- Local Ollama default (vs OpenAI default): matches D-0075 local-first.
- LangGraph now (vs hand-written state machine): L2 loops in 009 need it.
- LLM classifier (vs rules/small model): 4 classes, cheap enough locally.
- Outcome self-labelled by the LLM (vs separate judge): judge belongs to L2 evidence evaluation.

## Risks and open questions
- Local 7B model quality on classification and citation discipline: TBD - Requires confirmation (model choice, measured in 008).
- Latency targets (p95 first token < 3 s) with local LLM + retrieval p95 ~1.1 s (TD-0042).
- Summary drift over long conversations.
- Chat model name: TBD - Requires confirmation (recommend `qwen2.5:7b-instruct`).
