# ADR-0002: Hybrid retrieval: Qdrant dense + rank_bm25 + Cohere rerank

- ID: ADR-0002
- Status: Accepted
- Date: 2026-12-03
- Accepted by / on: sagar rana / 2026-12-03 (D-0008)
- Related specs: none yet
- Supersedes / Superseded by: keyword index (`rank_bm25`) superseded by [ADR-0005](0005-keyword-index-qdrant-sparse.md)

## Context
Owner chose Qdrant, OpenAI embeddings, `rank_bm25`, Cohere reranking (D-0002).

## Problem
Combine semantic and keyword retrieval for accurate, grounded answers.

## Decision
Query both Qdrant (dense, OpenAI embeddings) and a `rank_bm25` index, fuse results (fusion method TBD - Requires confirmation; Reciprocal Rank Fusion proposed), rerank top-N with Cohere.

## Alternatives considered
- Qdrant sparse vectors for keyword search: not chosen; owner picked `rank_bm25`.
- Postgres full-text search: not chosen.

## Consequences
- `rank_bm25` is in-memory: index must be rebuilt or persisted per process; affects Phase 2 scaling. Persistence approach TBD.
- Two paid APIs on the query path (OpenAI embeddings, Cohere).
