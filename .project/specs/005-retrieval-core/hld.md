# HLD: Retrieval core (RET)

Spec: [spec.md](spec.md) (to be written after this HLD is confirmed) · Diagram: [hld.html](hld.html)
Roadmap step 5. Planner (ADR-0007, D-0073); answers from the planning interview of 2026-12-11.

## Concept
Given a question, return the best chunks from the knowledge base, each with a citation. Steps:
1. Encode the question twice, with the same models used at index time: a dense vector (Qwen3 via Ollama, D-0075) and a sparse BM25 vector (FastEmbed).
2. Search both in one Qdrant query and merge them with Reciprocal Rank Fusion (RRF). RRF combines ranks, not raw scores, so neither search dominates just because its scores are larger.
3. Rerank the top 20 with Cohere. A cross-encoder reads the question and the chunk together, which is more accurate than comparing vectors.
4. Pick the final 8 with MMR (Maximal Marginal Relevance). MMR trades relevance against redundancy, so near-duplicate chunks don't fill the answer.

The agent (step 6) will call this service. In step 5 an Admin debug endpoint exposes it for testing and tuning.

## Architecture
- **Module `retrieval`** (the skeleton exists). Its public seam is `service.py` and `schemas.py` (MD-1).
  - `service.search(tenant_id, query, filters) -> SearchResult` runs the pipeline.
  - `api.py` holds the Admin-only `POST /retrieval/search` route.
  - `mmr.py` is pure logic.
- **Shared AI providers → `app/core/ai/`.** This is the same idea as msh-careflow `shared/ai`.
  - Move the `Embedder` (OpenAI-compatible: Ollama or OpenAI) and the BM25 `SparseEncoder` (FastEmbed) out of `chunking/` into core.
  - Chunking (indexing) and retrieval (query) then use one implementation. Index and query can't drift to different models.
  - Add `embed_query` (one text) next to `embed`.
- **Ports owned by retrieval (MD-4), adapters injected by `main.py` (MD-5):**
  - `IndexSearch.hybrid(tenant_id, dense, sparse, filters, prefetch, limit) -> list[Hit]`. Chunking implements it, because it owns the Qdrant collection and its payload. It is one Qdrant Query API call: prefetch `dense` and `bm25` (50 each), then `fusion: rrf`, with `tenant_id` always in the filter. It returns hits with their payload and dense vector (MMR needs the vector).
  - `Reranker.rerank(query, texts, top_n) -> scores`: a Cohere adapter in `core/ai`, switchable by setting. A local cross-encoder can be added later as a second adapter.
- **No jobs or sweeps.** Retrieval is synchronous, on the request path, and stores nothing.

## Data flow
1. An Admin sends `POST /retrieval/search {query, document_ids?, source?}`. The tenant comes from the JWT and is never taken from the body.
2. The query is encoded in parallel: dense `embed_query` and sparse `encode_query`.
3. `IndexSearch.hybrid` runs: prefetch 50 + 50, fused with RRF, returning the top 20 candidates with payload and dense vectors.
4. `Reranker` reorders those 20 with Cohere scores.
5. `mmr(λ=0.7)` selects 8, using the dense vectors for similarity between chunks.
6. The response lists hits in order, each with text, a citation, and per-stage scores (rrf, rerank, mmr rank), plus `degraded: [stage…]`.
   - The citation holds document_id, title, filename, version, section path, page_start/page_end, and `timestamp_start/end` (null until media ingestion arrives).
7. Storage: nothing new. Everything is read from the existing Qdrant points (FR-CHK-04 payload).

## Degradation (per stage)
| Failure | Behaviour |
|---|---|
| Embedding down | Use BM25 only (no fusion). Skip MMR (no vectors); take the top 8 after rerank. `degraded: ["dense", "mmr"]` |
| Cohere down or no key | Keep the RRF order. `degraded: ["rerank"]` |
| Qdrant down | 503 "search unavailable" |

Every degradation is logged with ids and stage only, never query text (PII).

## Key decisions
- Qdrant native RRF in a single query (Q2), not app-side fusion. App-side per-source weights are rejected for now.
- Cohere reranker behind a port (Q3). A local cross-encoder comes later, and would need an ADR if it becomes the default.
- Defaults are 50 → 20 → MMR 8, λ 0.7 (Q4). All are settings.
- Shared providers in `core/ai` plus a retrieval-owned `IndexSearch` port (Q8, the msh-careflow pattern). Rejected: retrieval querying Qdrant directly (two modules on one collection), and chunking owning the query encoders.
- Filters: tenant is always applied. `document_ids` and `source` are optional (Q7).
- Citation visibility for Platform users stays deferred (D-0006). The endpoint is Admin-only.

## Risks and open questions
- This supersedes part of ADR-0002 (fusion method). Recorded as [ADR-0008](../../../docs/adr/0008-rrf-fusion-qdrant-query-api.md) (Accepted, D-0081).
- Moving the embedder and BM25 into core touches chunking. The full chunking suite must stay green, and the old FR-CHK-12 id is duplicated in spec 004 (needs a trace fix).
- Cohere is a paid API. CI uses a fake behind a Reranker contract suite; the real Cohere test runs only when a key is set.
- Latency budget: p95 L1 time to first token < 3 s (overview). Target search < 1 s p95 locally: TBD - Requires confirmation.
- Evaluation (golden set, recall@k) belongs to the evaluation milestone. Step 5 adds only a few fixture-based relevance smoke tests.
