# Tasks: Retrieval core (RET)

Task IDs: `Milestone/task-name/NNN` (D-0023).

Batches: tasks sharing `Batch:` get one Evaluator pass, one `make verify-integration` and one commit (D-0054).

Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked (give reason).

- [x] Retrieval/core-ai/001 Move Embedder and SparseEncoder to `app/core/ai`; add `embed_query`; settings
  - Covers: FR-RET-02, NFR-RET-06, AC-RET-07
  - Depends on: -
  - Batch: B1
  - Seams (D-0071):
    - Embedder contract suite (existing) re-pointed at `core.ai`: catches a broken move or `embed_query` mismatch with `embed`; misses Ollama availability.
    - Chunking unit + integration suites unchanged in behaviour: catch indexing regressions from the move.
  - Output: app/core/ai/{__init__,embedding,sparse}.py, chunking imports, tests moved, retrieval settings in core/config.py + .env.example
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-12. Embedder + SparseEncoder moved to app/core/ai (git mv, no shims), chunking imports re-pointed; `embed_query` added (contract test cosine > 0.99 vs `embed`, fake + real Ollama under integration); retrieval/rerank settings with funnel validator (test_retrieval_settings 6 passed); .env.example + Compose env. Chunking unit + integration suites unchanged and green (AC-RET-07). TD-0041 (Qwen3 query instruction).
- [x] Retrieval/reranker/002 `Reranker` port, Cohere adapter, fake, contract suite
  - Covers: FR-RET-04, AC-RET-03
  - Depends on: Retrieval/core-ai/001
  - Batch: B1
  - Seams (D-0071):
    - Reranker contract suite against fake and Cohere (live only with `COHERE_API_KEY`): catches order/score mapping, top_n, timeout → `RerankUnavailable`; misses relevance quality.
  - Output: app/core/ai/rerank.py (httpx, D-0081), fake, contract tests
  - Verify: make verify
  - Evidence: 2026-12-12. app/core/ai/rerank.py: Reranker port, Ranked, CohereReranker over httpx (D-0081; pooled client, `aclose`), safe `RerankUnavailable` on HTTP error/bad shape/out-of-range index/timeout/no key; FakeReranker. Contract suite 3 tests × fake + real Cohere (real passed with the owner's trial key, 5 s timeout) + 5 adapter mapping tests over httpx MockTransport.
- [x] Retrieval/hybrid-search/003 `IndexSearch` port + chunking `QdrantIndexSearch` (prefetch + RRF, filters, vectors)
  - Covers: FR-RET-03, FR-RET-06, FR-RET-10, BR-RET-01, AC-RET-01, AC-RET-02
  - Depends on: Retrieval/reranker/002
  - Batch: B1
  - Seams (D-0071):
    - `IndexSearch.hybrid` against real Qdrant with real FastEmbed and fake dense vectors: catches fusion, tenant/document/source filters, vectors returned; misses rerank and MMR.
  - Output: retrieval/service.py (Protocol), retrieval/schemas.py, chunking/service.py `QdrantIndexSearch`, `source` payload index, integration test
  - Verify: make verify-integration
  - Evidence: 2026-12-12. IndexSearch port in retrieval.service; chunking QdrantIndexSearch + QdrantStore.hybrid: one Query API call, dense + bm25 prefetch fused by RRF, tenant (+document_ids, source) filter on legs and query, dense vectors returned; single-leg path; `source` payload index; malformed payload skipped (id-only log). test_retrieval_hybrid_live 4 passed (AC-RET-01, AC-RET-02, filters, single leg). B1 Evaluator PASS, 4 minors fixed (D-0083).
- [x] Retrieval/search-service/004 `search` pipeline, MMR, degradation
  - Covers: FR-RET-01, FR-RET-05, FR-RET-07, FR-RET-08, NFR-RET-04, NFR-RET-05, AC-RET-04, AC-RET-05
  - Depends on: Retrieval/query-guardrail/007
  - Batch: B2
  - Seams (D-0071):
    - `retrieval.service.search` with fakes for each port (Embedder, SparseEncoder, IndexSearch, Reranker): catches stage order, degradation matrix, citations, no text in logs; misses Qdrant behaviour (003).
    - `mmr` pure function: catches λ trade-off and duplicate removal.
  - Output: retrieval/{service,mmr,schemas}.py, unit tests
  - Verify: make verify
  - Evidence: 2026-12-12. SearchService: concurrent encode → hybrid → redacted rerank → MMR (pure mmr.py) → cited hits with per-stage scores; degradation matrix per spec (AC-RET-05), no text in logs. test_retrieval_search 12 passed, test_retrieval_mmr 4 passed. First integration pass after 004 (D-0082): 80 passed + 4 errors in the new hybrid fixture (nested asyncio.run), fixed, retrieval integration 8 passed.
- [x] Retrieval/api/005 Admin `POST /retrieval/search`, wiring in main.py
  - Covers: FR-RET-09, BR-RET-02, AC-RET-06
  - Depends on: Retrieval/search-service/004
  - Batch: B2
  - Seams (D-0071):
    - HTTP route against real stack (Postgres auth, Qdrant, fake Reranker, fake or Ollama embedder): catches 403/422/503, tenant from JWT, response shape; misses Cohere live.
  - Output: retrieval/api.py, main.py, integration test, docs/getting-started.md
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-12. Admin `POST /retrieval/search` (tenant from JWT, 422 empty/over-long query or empty document_ids, 503 search unavailable), wired in main.py lifespan (AsyncExitStack close, Qdrant client without version probe so the API starts with Qdrant down). test_retrieval_api_live 4 passed (FR-RET-09, AC-RET-06 incl. tenant in body ignored, 401/403/422, Qdrant down → 503). docs/getting-started.md updated.
- [x] Retrieval/telemetry/006 Stage spans, Prometheus metrics, Grafana "Retrieval" dashboard, latency check
  - Covers: NFR-RET-01, NFR-RET-02, NFR-RET-03, AC-RET-08, AC-RET-09
  - Depends on: Retrieval/api/005
  - Batch: B3
  - Seams (D-0071):
    - `/metrics` scrape after searches: catches metric names and bounded labels; misses dashboard rendering.
    - Grafana provisioning loaded in `monitoring` profile (manual check, screenshot path in evidence).
  - Output: retrieval/telemetry.py, monitoring/grafana/provisioning/dashboards/dashboards.yml, monitoring/grafana/dashboards/retrieval.json, docker-compose.yml mount, tests, latency evidence (50 searches p95)
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-12. retrieval/telemetry.py: spans retrieval.{search,encode,hybrid,rerank,mmr} (counts only), retrieval_search_duration_seconds, retrieval_stage_duration_seconds{stage}, retrieval_degraded_total{stage}, retrieval_hits (unit tests incl. no text in spans). Grafana dashboard "Retrieval" provisioned (folder EnterpriseRag, 5 panels, 1 s threshold) and checked live in Grafana 13.3.2; Prometheus `api-host` target for a host-run API. AC-RET-09 NOT met: 50 local searches (Ollama, Qdrant, Presidio, real Cohere trial key, paced for 10 calls/min): with 2 s timeout p95 1179-2356 ms; with 0.6 s (D-0084) p50 833 ms, p95 1090 ms, max 1281 ms, rerank ok 38/50; stage avg encode 200, hybrid 22, rerank 595, mmr 38 ms. TD-0042. B2+B3 Evaluator: round 1 FAIL (1 major fixed), round 2 PASS, 2 minors fixed (D-0085). Final make verify-integration 84 passed; make verify backend 538 passed (check-frontend fails on RAG_FRONTEND prettier, pre-existing).
- [x] Retrieval/query-guardrail/007 Move PII redactor to `app/core/guardrails`; redact query before rerank
  - Covers: FR-RET-11, AC-RET-10
  - Depends on: Retrieval/hybrid-search/003
  - Batch: B2
  - Seams (D-0071):
    - `PiiRedactor` contract (existing ingestion redaction tests re-pointed at core): catches a broken move; ingestion pipeline suite unchanged.
    - Query-redaction step with fake Reranker recording its input: catches unredacted text reaching Cohere and fail-closed behaviour; misses Presidio recall limits.
  - Output: app/core/guardrails/{__init__,pii}.py, ingestion imports, retrieval query redaction, tests, api memory check (make check-compose + docker stats)
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-12. Presidio engine moved to app/core/guardrails/pii.py (TextRedactor, PresidioTextRedactor); ingestion PresidioRedactor wraps it (redaction + pipeline tests unchanged, green). Retrieval redacts the query only for the Reranker call, fail closed (AC-RET-10 unit tests). API memory: Presidio + spaCy sm + bm25 peak ~467 MiB alone → planned api mem_limit 1g (Compose comment); API warms Presidio in a background task.
