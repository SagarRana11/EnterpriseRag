# Spec: Agent trace stream for Admins

Feature code: ATR
Status: Approved
Approved by: sagar rana Approved on: 2026-12-15 (D-0106)
Related ADRs: -

## Objective

Admins see what each L1/L2 agent step decided while a chat turn runs (classification, rewrite, sub-questions, expansions, HyDE, retrieved chunks, evidence verdict, retries, outcome), so the frontend can draw a live orchestration view (RAG_FRONTEND spec 008).

## Problem

SSE `step` events carry only a name (spec 008/009); step results are visible only in Langfuse.

## Scope

New agent `TraceEvent` emitted by every graph node; conversation relays it as SSE `trace` to Admins only; the same detail as Langfuse node spans and LLM generations (owner instruction, D-0107); contract in [docs/api/conversation-sse.md](../../../docs/api/conversation-sse.md).

## Non-scope

Persisting traces; per-sub-question hit lists (search_many merges all queries, FR-AGL-04); trace for non-Admins; replay of past turns.

## Functional requirements

- FR-ATR-01: Each agent node emits a `TraceEvent{node, data}` after it finishes: `classify` {intent, complex, route}, `rewrite` {query, rewritten}, `plan` {subquestions} or {fallback}, `enhance` {lanes: [{subquestion, expansions, hyde}], hyde_dropped} or {fallback}, `retrieve` / `retrieve_many` {loop, queries, hyde_count, hits, degraded}, `evaluate` {loop, sufficient, missing}, `reformulate` {loop, queries}, `answer` {outcome, cited}, `small_talk` / `decline` {}.
- FR-ATR-02: A hit in a trace is {n, document_id, title, page_start, page_end, section, score, snippet}; snippet is the first 300 chars of the chunk text.
- FR-ATR-03: Conversation relays trace events as SSE `event: trace` with `{"node", "data"}` only when the caller's role is `admin`; other users get the existing events unchanged.

- FR-ATR-04: In Langfuse each graph node is a child span `agent.<node>` of `agent.turn`, with input (what the node starts from), output (the FR-ATR-01 decision, hits with full chunk text) and WARNING level on fallback, error or dropped HyDE; content-gated by `LANGFUSE_TRACE_CONTENT` (FR-TRC-01).
- FR-ATR-05: Each LLM call is a Langfuse generation (`llm.complete`, `llm.json.<Schema>`, `llm.stream`) nested in its node span, with model, model parameters, prompt messages, output, token usage, and ERROR/WARNING level on transport failure or schema mismatch.

## Business rules

- BR-ATR-01: Trace content is Admin-only (D-0101: citations and chunk text are internal); traces are not persisted.
- BR-ATR-02: Trace emission never changes routing, outcome or the answer.

## Non-functional requirements

- NFR-ATR-01: A trace event is one SSE line of JSON ≤ 16 KB (8 hits × 300-char snippets).

## Acceptance criteria

- AC-ATR-01: A complex question run by an Admin streams trace events for classify, plan (3 sub-questions), enhance, retrieve_many, evaluate and answer, in step order.
- AC-ATR-02: The same turn run by a non-Admin streams no `trace` event.
- AC-ATR-03: An L2 fallback emits a plan or enhance trace with `fallback: "l1"` followed by a `retrieve` trace.

## Status

Approved (D-0106)
