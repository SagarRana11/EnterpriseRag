# Plan: Retrieval core (RET)

## Technical approach
See [hld.md](hld.md). Pipeline in `retrieval.service.search`: encode (dense ∥ sparse) → `IndexSearch.hybrid` (Qdrant prefetch 50+50, RRF, top 20, with vectors) → `Reranker.rerank` → `mmr` (pure) → `SearchResult`.

Shared providers `app/core/ai/` (NFR-RET-06):
- `embedding.py`: `Embedder` Protocol + `OpenAIEmbedder` moved from `chunking/embedding.py`; add `embed_query(text)`.
- `sparse.py`: `SparseEncoder` + `FastEmbedBm25` moved from `chunking/sparse.py`.
- `rerank.py`: `Reranker` Protocol + `CohereReranker` (timeout, errors → `RerankUnavailable`), fake; contract suite run against both (C-TST-4).
Chunking imports them from core; tests and fakes follow. Old modules deleted (no re-export shims).

Ports and adapters (MD-4, MD-5):
- `retrieval.service.IndexSearch` Protocol; `chunking.service.QdrantIndexSearch` implements it with the Qdrant Query API (`query_points` with two `Prefetch` + `FusionQuery(RRF)`, filter tenant + optional document_ids/source, `with_vectors=["dense"]`). Payload index on `source` added if missing (idempotent bootstrap).
- `main.py` builds the encoders, reranker and `IndexSearch` and injects them into retrieval.

Query guardrail (FR-RET-11, D-0080): move `PiiRedactor` + `PresidioRedactor` from `ingestion/redaction.py` to `app/core/guardrails/pii.py`; ingestion imports it from core. Retrieval redacts the query only for the Reranker call; fail closed.

Telemetry (NFR-RET-02/03): `retrieval/telemetry.py` defines metrics on the core `REGISTRY` and stage spans via the core tracer; Grafana dashboards provider `monitoring/grafana/provisioning/dashboards/dashboards.yml` + `monitoring/grafana/dashboards/retrieval.json`.

## Affected modules
`retrieval` (service, schemas, api, mmr, telemetry); `chunking` (imports from core, `QdrantIndexSearch`, `source` payload index); `core/ai` (new); `core/guardrails` (new, redactor moved from ingestion); `ingestion` (import path only); `core/config.py`; `main.py`; `monitoring/grafana/*`; `.env.example`; `docs/getting-started.md`.

## Architecture changes (ADR links)
[ADR-0008](../../../docs/adr/0008-rrf-fusion-qdrant-query-api.md) (Accepted, D-0081): fusion by Qdrant RRF in one query; supersedes the "fusion TBD" part of ADR-0002.

## Database changes
None.

## API / contract changes
- `POST /retrieval/search` (Admin): 200 `SearchResult`, 403, 422, 503.
- `retrieval.service.search`, `retrieval.schemas.{SearchFilters, SearchResult, Hit, Citation, StageScores}`.
- `chunking.service.QdrantIndexSearch` (implements retrieval's port).

## Settings (new)
`COHERE_API_KEY` (SecretStr, optional), `RERANK_PROVIDER=cohere`, `RERANK_MODEL=rerank-v3.5` (D-0080), `RERANK_TIMEOUT_S=0.6` (D-0084), `RETRIEVAL_PREFETCH=50`, `RETRIEVAL_CANDIDATES=20`, `RETRIEVAL_FINAL_K=8`, `RETRIEVAL_MMR_LAMBDA=0.7`, `RETRIEVAL_MAX_QUERY_CHARS=2000`.

## Dependencies needing approval
None. Cohere `/v2/rerank` is called with `httpx` (already a runtime dependency, pyproject), D-0081.

## Implementation sequence
001 → 002 → 003 (B1) → 007 → 004 → 005 (B2) → 006 (B3).

## Testing strategy
Seam-first TDD (D-0071). Unit: MMR (pure), service pipeline with fakes per port (degradation matrix AC-RET-05), Reranker contract suite with fake. Integration: real Qdrant hybrid + tenant isolation (AC-RET-01/02), HTTP route against real stack (AC-RET-06), chunking suite green (AC-RET-07), `/metrics` scrape (AC-RET-08). Live Cohere test skipped without key. Manual latency run (AC-RET-09).

## Risks and trade-offs
- Encoder move touches chunking: run full chunking unit + integration suites in B1.
- Duplicate FR-CHK-12 id in spec 004 (original + amendment): may trip `check-trace` once retrieval references it; fix via a spec 004 amendment note, not an edit of old text.
- Cohere network latency eats most of the 1 s budget; timeout 2 s means a slow Cohere can breach p95 — dashboard shows it; tune timeout after measurement.
- API process now loads Presidio + spaCy sm (was worker only): check api memory against the Compose 10 GiB budget (check-compose) in task 007.
- Returning dense vectors (1024 floats × 20) adds payload size; acceptable locally.
