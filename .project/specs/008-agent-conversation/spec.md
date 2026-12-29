# Spec: Agent L1 and conversation

Feature code: AGT
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-13
Related ADRs: ADR-0001 (module boundaries), ADR-0006 (module design rules)
HLD: [hld.md](hld.md). Interview: D-0100.

## Objective
Let any authenticated user hold a conversation whose knowledge questions are answered from ingested documents, grounded and cited, streamed with visible steps. Citations are internal: stored for Admin and observability, never sent to the user (D-0101).

## Problem
Retrieval exists (spec 005) but nothing turns a user message into an answer; `agent` and `conversation` modules are empty.

## Scope
LLM port and adapters; intent classification; follow-up rewrite; single-pass retrieval; grounded answer with citations; outcomes; conversation storage and memory; SSE API; tracing and latency metrics.

## Non-scope
Query enhancement (expand, HyDE), planning, decomposition, evidence evaluation, self-correction (spec 009). Full guardrails layer (step 9). Feedback, export, conversation list UI (steps 15/16). Retention job (step 17). Citations to users (D-0101, closes D-0006 for chat). Retrieval-accuracy dashboard over citations (evaluation step 15).

## Functional requirements
- FR-AGT-01: `LLM` port in `app/core/ai` with `complete`, `complete_json` (validated against a Pydantic schema) and `stream`; adapters Ollama (default) and OpenAI selected by `LLM_PROVIDER`.
- FR-AGT-02: Each turn is classified into `small_talk`, `knowledge`, `follow_up` or `out_of_scope` by a structured LLM call using the message plus memory.
- FR-AGT-03: `small_talk` replies without retrieval; `out_of_scope` replies with a fixed polite decline.
- FR-AGT-04: `follow_up` and `knowledge` messages are rewritten into one standalone query using recent turns and the summary before retrieval.
- FR-AGT-05: Retrieval searches once with the standalone query and, when that is a rewrite, with the message as typed too (`search_many`, reranked against the standalone query, D-0191); of its top 8 hits, those with a rerank score of at least `AGENT_MIN_CHUNK_SCORE` (default 0.4, D-0167) form numbered context; when they are fewer than `AGENT_MIN_CHUNKS` (default 5, D-0190), the best of the others fill up to that number, or all hits when fewer were found; without rerank scores all 8 are used.
- FR-AGT-06: The LLM cites context as `[n]` internally; cited hits are stored as citations (document, title, version, page/section, retrieval score, chunk text) on the assistant message and in the turn's Langfuse trace. `[n]` markers are stripped from the text streamed to and stored for the user; citations never reach the user (D-0101). A marker used as a noun after "according to", "based on", "per" or a phrase such as "stated in" becomes "the documents", so the sentence stays whole (D-0184); other forms are left to the prompt (TD-0084).
- FR-AGT-12: `GET /admin/conversations/{id}/messages/{mid}/citations` (Admin only) returns the stored citations with the retrieved chunk text for review.
- FR-AGT-07: Each knowledge answer carries an outcome `answered`, `partial`, `no_info`, `conflicting` or `retrieval_unavailable`, with wording rules per BR-AGT-01..04.
- FR-AGT-08: Conversations and messages are stored in Postgres with `tenant_id` and `user_id`.
- FR-AGT-09: Memory = last 6 turns verbatim + rolling summary, refreshed when older history exceeds `MEMORY_SUMMARY_TOKENS` (default 2000).
- FR-AGT-10: `POST /conversations` creates a conversation; `POST /conversations/{id}/messages` streams SSE events `step`, `token`, `done`, `error` (no citations, D-0101); `GET /conversations/{id}/messages` returns history.
- FR-AGT-11: The agent runs as a LangGraph graph behind `agent.service.run_turn`.

## Non-functional requirements
- NFR-AGT-01: p95 first token < 3 s, full answer < 15 s for L1 questions, measured locally; a miss becomes debt.
- NFR-AGT-02: Langfuse trace per turn with intent, rewrite, retrieval, LLM calls and outcome; Prometheus histograms for first-token and total latency, counter by intent and outcome.
- NFR-AGT-03: LLM provider swappable by env with no code change (C-ARCH-3); contract suite runs against fake and real adapters.

## Business rules
- BR-AGT-01: No relevant info → "I couldn't find sufficient information in the available documents to answer this question reliably. Could you provide additional details?"
- BR-AGT-02: Partial → answer only supported parts with citations, list what was not found, ask a clarifying question; never fill gaps from general knowledge.
- BR-AGT-03: Conflicting → present each source by name with what it says, then an assessment.
- BR-AGT-04: All retrieval down → "I'm temporarily unable to search documents, please retry."
- BR-AGT-05: A user reads and writes only their own conversations; Admin has no extra access in 008.
- BR-AGT-06: With `LLM_PROVIDER=openai`, text sent to the LLM is PII-redacted first, fail closed.

## User scenarios
Given a signed-in user, When they ask a question covered by an ingested document, Then steps stream (classifying, searching, answering), tokens stream without `[n]` markers, and the stored message has outcome `answered` and citations visible only to Admin.
Given a previous answer, When the user asks "and what about the second one?", Then the query is rewritten standalone and answered.
Given "hi", Then a reply without retrieval.

## Edge cases
Empty or > 4000-char message (422). Unknown or other user's conversation (404). Classifier returns invalid JSON (one retry, then treat as `knowledge`). Zero hits (`no_info`). Client disconnects mid-stream (partial answer not stored as complete; marked `interrupted`). Client gone before streaming starts: the user message is stored with no assistant reply (accepted, D-0103).

## Error handling
LLM unavailable → SSE `error` event, message stored with outcome `llm_unavailable`, 503 metric. Retrieval `SearchUnavailable` → BR-AGT-04.

## Security and permissions
Any authenticated role; JWT tenant + user scope every query; rate limit 20 req/min (existing); no raw prompts or user text in logs (IDs only).

## Acceptance criteria
- AC-AGT-01: LLM contract suite passes on fake and Ollama (OpenAI with key).
- AC-AGT-02: Classifier labels a fixed set of 20 sample messages with ≥ 18 correct on the local model.
- AC-AGT-03: Small talk produces no retrieval call; out-of-scope returns the decline.
- AC-AGT-04: Follow-up rewrite produces a standalone query using memory (seam test with fake LLM asserts prompt contains turns + summary).
- AC-AGT-05: Knowledge answer streams `step`, `token`, `done` in order with no `[n]` markers and no citation data (also when a marker is split across tokens); stored citations match the `[n]` the LLM used.
- AC-AGT-11: Citations endpoint returns 403 for a non-Admin and the cited chunks for an Admin; the Langfuse turn trace carries the cited documents and pages.
- AC-AGT-06: Each outcome path (answered, no_info, retrieval_unavailable, llm_unavailable) stores the right outcome and text.
- AC-AGT-07: Another user's conversation returns 404; tenant filter applied.
- AC-AGT-08: Summary refreshes after history exceeds the threshold; prompt holds ≤ 6 turns.
- AC-AGT-09: Live e2e against the owner stack answers a question on an ingested sample with a citation.
- AC-AGT-10: Latency measured over 20 questions and reported (NFR-AGT-01).

## Dependencies
Spec 005 retrieval; Ollama chat model pulled locally; new Python deps `langgraph`, `sse-starlette` (approved D-0100 for LangGraph; SSE lib TBD - Requires confirmation, else FastAPI `StreamingResponse`).

## Open questions
- Local chat model: TBD - Requires confirmation (recommend `qwen2.5:7b-instruct`).
- SSE library vs plain `StreamingResponse`: TBD - Requires confirmation (recommend plain).
