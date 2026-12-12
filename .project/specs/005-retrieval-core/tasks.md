# Tasks: Retrieval core (RET)

Task IDs: `Milestone/task-name/NNN` (D-0023).

Batches: tasks sharing `Batch:` get one Evaluator pass, one `make verify-integration` and one commit (D-0054).

Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked (give reason).

- [ ] Retrieval/core-ai/001 Move Embedder and SparseEncoder to `app/core/ai`; add `embed_query`; settings
  - Covers: FR-RET-02, NFR-RET-06, AC-RET-07
  - Depends on: -
  - Batch: B1
  - Seams (D-0071):
    - Embedder contract suite (existing) re-pointed at `core.ai`: catches a broken move or `embed_query` mismatch with `embed`; misses Ollama availability.
    - Chunking unit + integration suites unchanged in behaviour: catch indexing regressions from the move.
  - Output: app/core/ai/{__init__,embedding,sparse}.py, chunking imports, tests moved, retrieval settings in core/config.py + .env.example
  - Verify: make verify && make verify-integration
  - Evidence:
- [ ] Retrieval/reranker/002 `Reranker` port, Cohere adapter, fake, contract suite
  - Covers: FR-RET-04, AC-RET-03
  - Depends on: Retrieval/core-ai/001
  - Batch: B1
  - Seams (D-0071):
    - Reranker contract suite against fake and Cohere (live only with `COHERE_API_KEY`): catches order/score mapping, top_n, timeout → `RerankUnavailable`; misses relevance quality.
  - Output: app/core/ai/rerank.py (httpx, D-0081), fake, contract tests
  - Verify: make verify
  - Evidence:
- [ ] Retrieval/hybrid-search/003 `IndexSearch` port + chunking `QdrantIndexSearch` (prefetch + RRF, filters, vectors)
  - Covers: FR-RET-03, FR-RET-06, FR-RET-10, BR-RET-01, AC-RET-01, AC-RET-02
  - Depends on: Retrieval/reranker/002
  - Batch: B1
  - Seams (D-0071):
    - `IndexSearch.hybrid` against real Qdrant with real FastEmbed and fake dense vectors: catches fusion, tenant/document/source filters, vectors returned; misses rerank and MMR.
  - Output: retrieval/service.py (Protocol), retrieval/schemas.py, chunking/service.py `QdrantIndexSearch`, `source` payload index, integration test
  - Verify: make verify-integration
  - Evidence:
- [ ] Retrieval/search-service/004 `search` pipeline, MMR, degradation
  - Covers: FR-RET-01, FR-RET-05, FR-RET-07, FR-RET-08, NFR-RET-04, NFR-RET-05, AC-RET-04, AC-RET-05
  - Depends on: Retrieval/query-guardrail/007
  - Batch: B2
  - Seams (D-0071):
    - `retrieval.service.search` with fakes for each port (Embedder, SparseEncoder, IndexSearch, Reranker): catches stage order, degradation matrix, citations, no text in logs; misses Qdrant behaviour (003).
    - `mmr` pure function: catches λ trade-off and duplicate removal.
  - Output: retrieval/{service,mmr,schemas}.py, unit tests
  - Verify: make verify
  - Evidence:
- [ ] Retrieval/api/005 Admin `POST /retrieval/search`, wiring in main.py
  - Covers: FR-RET-09, BR-RET-02, AC-RET-06
  - Depends on: Retrieval/search-service/004
  - Batch: B2
  - Seams (D-0071):
    - HTTP route against real stack (Postgres auth, Qdrant, fake Reranker, fake or Ollama embedder): catches 403/422/503, tenant from JWT, response shape; misses Cohere live.
  - Output: retrieval/api.py, main.py, integration test, docs/getting-started.md
  - Verify: make verify && make verify-integration
  - Evidence:
- [ ] Retrieval/telemetry/006 Stage spans, Prometheus metrics, Grafana "Retrieval" dashboard, latency check
  - Covers: NFR-RET-01, NFR-RET-02, NFR-RET-03, AC-RET-08, AC-RET-09
  - Depends on: Retrieval/api/005
  - Batch: B3
  - Seams (D-0071):
    - `/metrics` scrape after searches: catches metric names and bounded labels; misses dashboard rendering.
    - Grafana provisioning loaded in `monitoring` profile (manual check, screenshot path in evidence).
  - Output: retrieval/telemetry.py, monitoring/grafana/provisioning/dashboards/dashboards.yml, monitoring/grafana/dashboards/retrieval.json, docker-compose.yml mount, tests, latency evidence (50 searches p95)
  - Verify: make verify && make verify-integration
  - Evidence:
- [ ] Retrieval/query-guardrail/007 Move PII redactor to `app/core/guardrails`; redact query before rerank
  - Covers: FR-RET-11, AC-RET-10
  - Depends on: Retrieval/hybrid-search/003
  - Batch: B2
  - Seams (D-0071):
    - `PiiRedactor` contract (existing ingestion redaction tests re-pointed at core): catches a broken move; ingestion pipeline suite unchanged.
    - Query-redaction step with fake Reranker recording its input: catches unredacted text reaching Cohere and fail-closed behaviour; misses Presidio recall limits.
  - Output: app/core/guardrails/{__init__,pii}.py, ingestion imports, retrieval query redaction, tests, api memory check (make check-compose + docker stats)
  - Verify: make verify && make verify-integration
  - Evidence:
