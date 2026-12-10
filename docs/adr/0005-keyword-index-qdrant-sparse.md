# ADR-0005: Keyword index as Qdrant sparse vectors

- ID: ADR-0005
- Status: Accepted
- Date: 2026-12-09
- Accepted by / on: sagar rana / 2026-12-09 (D-0063)
- Related specs: [spec 004](../../.project/specs/004-chunking-indexing/spec.md)
- Supersedes / Superseded by: supersedes the keyword-index part of [ADR-0002](0002-hybrid-retrieval.md)

## Context
[ADR-0002](0002-hybrid-retrieval.md) chose `rank_bm25` for keyword search and left its persistence TBD. `rank_bm25` is in-memory, so every process must rebuild or load the whole index, and every change means a rebuild. Phase 1 is tenant-ready (D-0032), and Phase 2 scales out. In the spec 004 interview the owner chose Qdrant sparse vectors (D-0062).

## Problem
Keep a persistent, tenant-filtered keyword index that updates per chunk and does not have to be held in API or worker memory.

## Decision
Store a BM25-style sparse vector for each chunk in the same Qdrant point as its dense vector (named vectors `dense` and `sparse`). Use Qdrant's IDF modifier so that document frequency is computed server-side. Tokenisation happens in an adapter (C-ARCH-3). Tenant filtering uses the same payload filter as dense search. The dense side of ADR-0002, fusion (still TBD) and Cohere reranking are unchanged.

## Alternatives considered
- `rank_bm25` with a pickled index in MinIO: full rebuild on every change, and the index must be loaded into memory in each process.
- Postgres full-text search: persistent and transactional, but `ts_rank` is not BM25, and it would be a second search store.

## Consequences
- One store for both kinds of search; deletes and swaps of a version's chunks are single Qdrant operations.
- `rank_bm25` is dropped from tech-stack.md once this ADR is Accepted.
- Keyword scoring depends on our own tokenizer (to be chosen in plan 004) and on Qdrant's IDF support.
- When Accepted, ADR-0002 gets a "Superseded by ADR-0005 (keyword index)" link; its other parts stay in force.
