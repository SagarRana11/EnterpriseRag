# HLD: Agent L2 and query enhancement (roadmap step 8, second spec)

Spec: [009](spec.md). Builds on [spec 008](../008-agent-conversation/hld.md). Interview: D-0104. Diagram: [hld.html](hld.html).

## Concept
Simple questions keep the fast L1 path. When the classifier marks a knowledge or follow-up question as complex, the agent plans: it splits the question into up to 3 sub-questions, enhances each (expand + HyDE), retrieves them through one retrieval call that merges the results, judges whether the evidence is enough, and when not, reformulates from what is missing and retrieves again (at most 2 times). Then it answers once over the combined numbered context, exactly as L1 does (citations internal, D-0101).

## Architecture
- `agent` graph gains nodes: `plan`, `enhance`, `retrieve_many`, `evaluate`, `reformulate`; `classify` returns `complex`. Routing: complex and `AGENT_L2_ENABLED` → L2 path, else L1.
- `retrieval.service` gains `search_many(tenant_id, queries, hyde_texts, filters)`: dense + sparse per query (HyDE text replaces the dense query vector only), all candidates fused by RRF, deduplicated by chunk, then the existing rerank (against the main question) and MMR. Ports unchanged (`IndexSearch`, `Reranker`).
- Telemetry: `level` label (`l1`/`l2`) on agent metrics, loop count histogram, new steps on the turn trace.

## Data flow (L2)
classify (complex) → plan (≤3 sub-questions) → enhance (2 expansions + HyDE per sub-question) → `search_many` → evaluate `{sufficient, missing}` → insufficient and loops < 2: reformulate from `missing` → `search_many` again (hits merged) → answer (stream, filter, outcome) → done. Any L2 node failure → L1 path for the rest of the turn, recorded in `degraded`.

## Key decisions / alternatives rejected
- Complexity flag in the classify call (vs L2 for every turn): keeps L1 latency.
- Merge in retrieval (vs in agent): one rerank + MMR, no duplicated fusion.
- Answer groundedness judge deferred to guardrails (step 9).

## Risks and open questions
- 7B model plan/judge quality; measured on 10 complex questions once data is ingested.
- L2 latency (soft budget p95 30 s, TBD - Requires confirmation after measurement).
- HyDE on a local model may hallucinate terms; dense leg only, BM25 still uses real queries.
