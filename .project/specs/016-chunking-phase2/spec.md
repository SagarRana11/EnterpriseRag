# Spec: Chunking phase 2 and eval baseline fixes

Feature code: CK2
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-22
Related ADRs: ADR-0001, ADR-0005 · HLD: [hld.md](hld.md) · Decisions: D-0144, D-0145

## Objective
Fix the four problems the fintech-eval baseline run (2026-12-22) found, and deliver roadmap step 11 (Chunking phase 2: semantic + contextual), so that paraphrased questions find their evidence.

## Problem
The baseline run showed four problems:
- Rerank degraded on part of the searches (9 of 60 by the owner's report; `retrieval.rerank_degraded_share` is 0.32 in `reports/baseline.json`). The cause is not known: the 10 calls/min key limit, or the 0.6 s timeout (D-0084).
- Three false redactions (RC-POL-001 v3.1, v3.2, and the scanned remittance memo).
- `chunk.table_header_kept` is 0.000.
- Paraphrase retrieval is weak: recall@5 0.57, MRR 0.59. Q026 and Q027 were lost at the retrieve step although their evidence was indexed.

## Scope
- Find the cause of each problem before fixing it.
- Reranker: log why it failed, retry once on 429, and set the timeout from measurement.
- Fix the false redactions that remain after D-0138.
- Correct the fintech-eval table check (the eval repo, not the backend).
- Contextual chunking: an LLM blurb per chunk, used for embedding and BM25.
- Semantic boundaries inside a section.
- Re-index existing documents, then save a new baseline.

## Non-scope
- Table-aware, parent-child and timestamp chunking (roadmap steps 12, 14).
- Query rewriting, HyDE and fusion tuning.
- Hard numeric targets: success means improvement over the baseline (D-0144).

## Functional requirements
- FR-CK2-01: When rerank fails, the log records the cause class (timeout, HTTP status, bad output) at info level, without the query or the provider message (NFR-RET-04).
- FR-CK2-02: On HTTP 429 the reranker retries once, waiting for `Retry-After` (or 1 s if it is missing), and only if the wait fits within `rerank_retry_budget_s`. Otherwise it raises `RerankUnavailable` and search falls back to the fused order (FR-RET-08).
- FR-CK2-03: `rerank_timeout_s` is set from the measured Cohere p95, in a decision that supersedes D-0084 if the value changes.
- FR-CK2-04: The false redactions that the eval still finds after D-0138 are fixed, and each one gets a regression fixture.
- FR-CK2-05: The fintech-eval `table_header_kept` check finds the separator row as the line after the table header, wherever the context lines put it.
- FR-CK2-06: Each chunk gets a context blurb of at most `chunk_context_max_tokens` (default 100). An internal `contextualizer` produces it through the `LLM` port from the whole document and the chunk.
- FR-CK2-07: Dense and sparse vectors are computed from `context + "\n\n" + text`. The payload keeps `text` (shown and cited, unchanged) and `context` as separate fields.
- FR-CK2-08: If the LLM call fails, the context falls back to the chunk's heading path. The chunk is still indexed, and the fallback count is recorded on the trace.
- FR-CK2-09: The chunker splits a section at semantic boundaries before applying the token limit. The method is chosen by an eval A/B in task Chunking2/semantic/006 and recorded as a decision.
- FR-CK2-10: `chunk_index_state.chunker_version` marks rows made by an older chunker as outdated. The sweep re-indexes them.
- FR-CK2-11 (amendment 2026-12-28, D-0189): Chunks of a spreadsheet (XLSX) get the heading path as context, without an LLM call. This narrows FR-CK2-06 for that file type; FR-CK2-07 still applies. `chunker_version` is not raised, so spreadsheets already indexed keep their contexts until they are indexed again.

## Non-functional requirements
- NFR-CK2-01: Search p95 stays at or below 1 s with a healthy reranker (NFR-RET-01). The retry counts against that budget.
- NFR-CK2-02: The LLM cost of contextualizing per 100 pages is measured and recorded in the task evidence.
- NFR-CK2-03: Chunking stays microservice-splittable: the contextualizer is internal to the module, and other modules reach chunking only through `service`/`schemas` (C-ARCH-1).

## Business rules
- BR-CK2-01: Citations and displayed text never include the generated blurb.
- BR-CK2-02: The blurb is built from parsed text that has already been PII-redacted, never from the raw file.

## User scenarios
Given a policy whose chunk says "the relationship manager may request withdrawal of the STR", when a user asks "boss wants me to drop a report", then that chunk is in the top 5.

## Edge cases
- A document longer than the LLM context window: send a truncated window around the chunk (head and tail of the document plus the chunk).
- A table chunk: the blurb comes before the existing table context line.
- An empty LLM answer: use the heading-path fallback.

## Error handling
- LLM unavailable or bad output: heading-path fallback (FR-CK2-08).
- Rerank failure: degrade (FR-CK2-02).

## Security and permissions
- The LLM sees redacted text only (BR-CK2-02).
- Logs carry no document text or query.

## Acceptance criteria
- AC-CK2-01: A unit test shows a 429 with `Retry-After` within budget is retried once and succeeds, and one over budget degrades. The log has the cause class.
- AC-CK2-02: The eval with `--pace 7` gives `rerank_degraded_share` = 0.
- AC-CK2-03: The eval gives `parse.false_redactions_total` = 0, and the regression fixtures pass.
- AC-CK2-04: The corrected `table_header_kept` check matches what can be seen in a sample of table chunks.
- AC-CK2-05: Every indexed chunk has a non-empty `context`. Unit tests cover the fallback path.
- AC-CK2-06: The final eval run shows recall@5 and MRR above the 2026-12-22 baseline, Q026 and Q027 are inspected, and `--save-baseline` is run.
- AC-CK2-07: A unit test shows an XLSX document is indexed with heading-path contexts and no LLM call.

## Dependencies
- Specs 004 and 005 (Implemented), and D-0138 redactor changes (uncommitted).
- Eval credentials (`RAG_EMAIL`, `RAG_PASSWORD`) supplied by the owner.

## Open questions
- Semantic method: decided in task 006.
- Whether the reranker scores blurb + text or text only: decided by an A/B in task 005.
