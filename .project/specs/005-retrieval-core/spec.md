# Spec: Retrieval core (RET)

Feature code: RET
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-12 (D-0081)
Related ADRs: [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md), [ADR-0002](../../../docs/adr/0002-hybrid-retrieval.md), [ADR-0004](../../../docs/adr/0004-observability-stack.md), [ADR-0005](../../../docs/adr/0005-keyword-index-qdrant-sparse.md), [ADR-0008](../../../docs/adr/0008-rrf-fusion-qdrant-query-api.md) (Accepted, D-0081)
HLD: [hld.md](hld.md) · [hld.html](hld.html). Interview answers: D-0079, D-0080.

## Objective
Given a question, return the best chunks of the tenant's knowledge base with citations (roadmap milestone 5), so that the agent (milestone 6) can ground its answers. Pipeline: dense + BM25 search, RRF fusion, Cohere rerank, MMR.

## Problem
Spec 004 indexes chunks in Qdrant, but nothing searches them yet.

## Scope
- Module `retrieval` (skeleton exists): `service.search`, Admin-only debug route `POST /retrieval/search`.
- Shared AI providers in `app/core/ai/`: the dense `Embedder` and BM25 `SparseEncoder` move out of `chunking/`; new `Reranker` (Cohere).
- `IndexSearch` port owned by retrieval, implemented by chunking (owner of the Qdrant collection).
- Per-stage degradation.
- Query guardrail: PII redaction of the query before it leaves the host (Cohere), with the shared Presidio redactor moved to `app/core/guardrails` (D-0080).
- Telemetry: OTel spans and Prometheus metrics per stage, plus a provisioned Grafana dashboard.

## Non-scope
- Answer generation, agent, conversation (milestone 6).
- Query rewrite, expansion, HyDE (milestone 8).
- Graph and SQL retrieval (milestones 10, 11).
- Golden-set evaluation, recall@k (evaluation milestone).
- Retrieval cache (Phase 5, D-0018, D-0032).
- Citation visibility for Platform users (D-0006).

## Functional requirements
- FR-RET-01: `retrieval.service.search(tenant_id, query, filters)` returns a `SearchResult` with up to `RETRIEVAL_FINAL_K` (default 8) hits in rank order.
- FR-RET-02: The query is encoded with the same providers used at index time: dense `embed_query` (core `Embedder`, D-0075) and sparse `encode_query` (core `SparseEncoder`, FastEmbed `Qdrant/bm25`), run concurrently.
- FR-RET-03: Hybrid search is one Qdrant Query API call: prefetch `dense` and `bm25` (`RETRIEVAL_PREFETCH`, default 50 each), fused with Qdrant RRF, limited to `RETRIEVAL_CANDIDATES` (default 20). Each hit carries its payload and dense vector (ADR-0008).
- FR-RET-04: Candidates are reranked with Cohere through the `Reranker` port (`RERANK_PROVIDER=cohere`, `RERANK_MODEL`). Each candidate is sent as its document name and text (D-0192).
- FR-RET-05: MMR selects the final hits from the reranked list, λ = `RETRIEVAL_MMR_LAMBDA` (default 0.7), using cosine similarity of the dense vectors.
- FR-RET-06: Filters: `tenant_id` is always applied and comes from the JWT, never from the body. Optional `document_ids` (list) and `source` filters.
- FR-RET-07: Each hit has `text`, `citation` {document_id, title, filename, version, section, page_start, page_end, timestamp_start, timestamp_end (null until milestone 12)} and `scores` {rrf, rerank, mmr_rank}.
- FR-RET-08: `SearchResult.degraded` lists the stages skipped: `dense`, `rerank`, `mmr` (see Error handling).
- FR-RET-09: `POST /retrieval/search {query, document_ids?, source?, departments?}` (Super Admin, and Dept Admin for the departments they administer plus Org-wide, D-0194) returns the `SearchResult`. Query length 1..`RETRIEVAL_MAX_QUERY_CHARS` (default 2000), else 422.
- FR-RET-11: Before reranking, the query is PII-redacted with the shared `PiiRedactor` (Presidio, identifier types per D-0051, D-0052); only the redacted query is sent to Cohere. Document names are redacted the same way (D-0192). Dense and BM25 encoding stay local and use the original query. Redactor failure: skip rerank, `degraded: ["rerank"]` (never send unredacted text, fail closed).
- FR-RET-10: Only chunks of the active, indexed version of live documents are returned (BR-CHK-01; the swap window of FR-CHK-06 may return both versions briefly).

## Non-functional requirements
- NFR-RET-01: Search latency p95 < 1 s on the local stack (embedding local, Cohere live), measured by the `retrieval_search_duration_seconds` histogram (D-0079).
- NFR-RET-02: Telemetry: one OTel span per stage (`retrieval.encode`, `retrieval.hybrid`, `retrieval.rerank`, `retrieval.mmr`) under the request span; Prometheus histograms `retrieval_search_duration_seconds` and `retrieval_stage_duration_seconds{stage}`, counters `retrieval_degraded_total{stage}` and `retrieval_hits` (histogram of final count). Labels are bounded (stage names only).
- NFR-RET-03: A Grafana dashboard "Retrieval" is provisioned as code (ADR-0004): search p50/p95/p99 with the 1 s target line, per-stage p95, degraded rate per stage, request rate and error rate of `/retrieval/search`.
- NFR-RET-04: Logs, spans and metrics carry ids, counts and stage names only, never query or chunk text (NFR-CHK-04, conventions Security).
- NFR-RET-05: Retrieval reads Qdrant only through `IndexSearch`; other modules use retrieval only via `retrieval.service` / `retrieval.schemas` (C-ARCH-1, NFR-FND-02).
- NFR-RET-06: Index and query use one implementation of each encoder (`app/core/ai`), so the models cannot drift.

## Business rules
- BR-RET-01: A search never returns another tenant's chunks.
- BR-RET-02: The search route returns raw passages, so only Super Admins and Dept Admins can call it; a Dept Admin never gets passages of a department they do not administer (D-0194). Everyone else asks in the chat.

## User scenarios
- Given an indexed PDF about leave policy, When an Admin searches "how many days of annual leave", Then the top hits come from that PDF with page numbers and section path.
- Given Cohere is down, When an Admin searches, Then hits come back in RRF order and `degraded = ["rerank"]`.
- Given Ollama is down, When an Admin searches, Then BM25-only hits come back and `degraded = ["dense", "mmr"]`.
- Given the monitoring profile is up, When searches run, Then the Grafana "Retrieval" dashboard shows latency per stage against the 1 s target.

## Edge cases
- Empty index or no match: 200 with `hits = []`.
- Fewer candidates than `RETRIEVAL_FINAL_K`: return what exists.
- Query with only stopwords: sparse vector empty → dense-only prefetch, not degraded.
- `document_ids` naming another tenant's documents: no hits (tenant filter wins).
- Duplicate chunk text across versions in the swap window: MMR reduces it.

## Error handling
| Failure | Behaviour |
|---|---|
| Embedding unavailable | BM25 only (no fusion), skip MMR, top `FINAL_K` after rerank; `degraded: ["dense","mmr"]` |
| Cohere unavailable, timeout or no key | Keep RRF order; `degraded: ["rerank"]` |
| PII redactor fails | Skip rerank (fail closed); `degraded: ["rerank"]` |
| Qdrant unavailable | 503 "search unavailable" |
| Both embedding and BM25 fail | 503 "search unavailable" |
Each degradation is logged (stage, ids) and counted in `retrieval_degraded_total`. Cohere timeout `RERANK_TIMEOUT_S` (default 2).

## Security and permissions
- `COHERE_API_KEY` from settings only (SecretStr). Chunk text and the query are sent to Cohere; allowed by D-0002; text is PII-redacted at ingestion (FR-ING-11). The query is PII-redacted before it goes to Cohere (FR-RET-11, D-0080).
- Super Admin and Dept Admin route (BR-RET-02); tenant from JWT (BR-RET-01, BR-RET-02).
- Existing rate limit applies (20 req/min, roadmap step 2).

## Acceptance criteria
- AC-RET-01: Hybrid search on real Qdrant returns a keyword-only match (BM25) and a paraphrase match (dense) for fixture documents.
- AC-RET-02: Another tenant's search returns none of the fixtures' chunks.
- AC-RET-03: Rerank reorders candidates (fake Reranker in CI; real Cohere test runs only when `COHERE_API_KEY` is set).
- AC-RET-04: MMR drops a near-duplicate chunk in favour of a different relevant one.
- AC-RET-05: Each degradation row in Error handling produces the stated response and `degraded` list.
- AC-RET-06: A user who administers no department gets 403; a Dept Admin gets hits of their own department only and 403 for another (D-0194); empty or over-long query gets 422.
- AC-RET-07: Chunking indexing still passes its full suite after the encoders move to `app/core/ai`.
- AC-RET-08: After searches, `/metrics` exposes the retrieval metrics, and the Grafana dashboard JSON is provisioned and loads in the `monitoring` profile.
- AC-RET-10: A query containing an email and a phone number reaches the Reranker with both redacted; dense/sparse encoders get the original; a failing redactor yields `degraded: ["rerank"]` and no Reranker call.
- AC-RET-09: Search p95 < 1 s over 50 local searches against the e2e fixtures (manual check, recorded as evidence).

## Amendments
### 2026-12-12: rerank timeout (D-0084)
- Error handling: the Cohere timeout `RERANK_TIMEOUT_S` defaults to 0.6 s, not 2 s. Measured with a trial key, Cohere averages ~740 ms and slow calls pushed search p95 to 1.2-2.4 s; a timed-out call degrades rerank (`degraded: ["rerank"]`), so search p95 stays under 1 s (NFR-RET-01). Re-measure with a production key.

## Dependencies
- Spec 004 Implemented (D-0078): Qdrant collection with `dense` + `bm25`, payload FR-CHK-04.
- Cohere called over `httpx` (existing runtime dependency), no new dependency (D-0081).
- Cohere API key for the live test.
- ADR-0008 Accepted (D-0081).

## Open questions
- None open. Cohere model `rerank-v3.5` (D-0080).
