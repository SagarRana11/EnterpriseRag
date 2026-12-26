# Spec: Agent L2 and query enhancement

Feature code: AGL
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-14
Related ADRs: ADR-0008 (RRF fusion)
HLD: [hld.md](hld.md). Interview: D-0104. Builds on [spec 008](../008-agent-conversation/spec.md).

## Objective
Answer complex questions better by planning, enhancing queries, judging evidence and retrying, while simple questions keep the L1 fast path.

## Problem
L1 retrieves once with one query; multi-part or comparison questions and vague phrasing miss evidence.

## Scope
Complexity routing; planning/decomposition; query expansion and HyDE; multi-query retrieval with merge; evidence evaluation; self-correction (≤2); L2 → L1 degradation; steps, metrics, settings.

## Non-scope
Answer faithfulness and citation validation (guardrails, step 9). SQL and graph routes (steps 12, 13). Tools beyond retrieval (Phase 4).

## Functional requirements
- FR-AGL-01: The classifier also returns `complex` (bool); knowledge and follow-up turns with `complex` and `AGENT_L2_ENABLED` take the L2 path, others L1.
- FR-AGL-02: Planning splits the standalone question into 1..`AGENT_MAX_SUBQUESTIONS` (default 3) sub-questions (structured output).
- FR-AGL-03: Each sub-question gets `AGENT_EXPANSIONS` (default 2) alternative phrasings and, when `AGENT_HYDE`, one short hypothetical answer.
- FR-AGL-04: `retrieval.service.search_many` searches all queries (HyDE text used for the dense vector only), fuses candidates by RRF, deduplicates by chunk, reranks against the main question and applies MMR; returns the same `SearchResult`.
- FR-AGL-05: Evidence evaluation returns `{sufficient, missing[]}` over the top hits.
- FR-AGL-06: When insufficient, the agent reformulates queries from `missing` and retrieves again, at most `AGENT_MAX_RETRIES` (default 1, D-0181) times; new hits merge with earlier ones (deduplicated, best rank kept, capped at final k).
- FR-AGL-07: The answer is generated once over the final context, with the spec 008 answer rules, filter and outcomes.
- FR-AGL-08: New SSE step names `planning`, `expanding`, `evaluating`, `retrying`.

## Non-functional requirements
- NFR-AGL-01: L1 latency unchanged (the complexity flag rides on the classify call).
- NFR-AGL-02: Agent metrics carry `level` (`l1`, `l2`); histogram of retry loops; L2 p95 measured, soft budget 30 s.
- NFR-AGL-03: No user text in logs or OTel attributes; L2 prompts on the Langfuse trace only with the content flag.

## Business rules
- BR-AGL-01: Never more than 1 retry loop per turn.
- BR-AGL-02: After the last loop still insufficient: answer what is supported (outcome `partial`) or the no-info text when nothing is relevant.
- BR-AGL-03: Any L2 node failure (LLM unavailable or bad output) falls back to L1 for the rest of the turn and records `l2:<node>` in `degraded`; HyDE failure only drops HyDE.
- BR-AGL-04: Citations stay internal (D-0101).

## User scenarios
Given "Compare the leave policy for full-time and part-time staff", When sent, Then steps show planning, expanding, searching, evaluating, answering and the answer covers both parts.
Given evidence missing for one part, Then a retrying step appears at most twice and the answer is `partial` if still missing.

## Edge cases
Planner returns 0 or > 3 sub-questions (clamp to 1..3; 0 → the question itself). Duplicate queries (deduplicated before search). Expansion identical to the question (dropped).

## Error handling
`SearchUnavailable` in L2 → BR-AGT-04 as in 008. LLM unavailable at answer → as in 008.

## Security and permissions
As spec 008; tenant filter applied on every query of `search_many`.

## Acceptance criteria
- AC-AGL-01: A complex turn runs plan → enhance → retrieve → evaluate → answer (seam test, fake LLM/search).
- AC-AGL-02: A simple turn takes L1 with no L2 LLM calls.
- AC-AGL-03: Insufficient evidence triggers reformulation; loops stop at 1 (D-0181); final outcome `partial` when still insufficient.
- AC-AGL-04: Planner/evaluator failure falls back to L1 and `degraded` lists it; HyDE failure drops only HyDE.
- AC-AGL-05: `search_many` fuses, deduplicates, reranks once and applies the tenant filter on every query (real Qdrant).
- AC-AGL-06: Metrics labelled by level; loop histogram observed.
- AC-AGL-07: Live: 10 complex questions on ingested data answered with ≥ 1 citation each on qwen2.5:7b-instruct; L2 p95 reported.

## Dependencies
Spec 008 (graph, LLM port, conversation). Ingested sample data for AC-AGL-07 (shared with AC-AGT-09/10).

## Open questions
- L2 latency budget after measurement: TBD - Requires confirmation.
