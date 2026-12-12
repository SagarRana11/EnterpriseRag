# ADR-0008: Hybrid fusion by Qdrant RRF in one Query API call

- ID: ADR-0008
- Status: Accepted
- Date: 2026-12-12
- Accepted by / on: sagar rana / 2026-12-12 (D-0081)
- Related specs: [005 Retrieval core](../../.project/specs/005-retrieval-core/spec.md)
- Supersedes / Superseded by: supersedes the "fusion method TBD" part of [ADR-0002](0002-hybrid-retrieval.md)

## Context
ADR-0002 left the fusion method TBD (RRF proposed). ADR-0005 put dense and BM25 sparse vectors in one Qdrant point, so Qdrant can fuse both searches itself.

## Problem
How to merge dense and BM25 results before reranking.

## Decision
One Qdrant Query API call: prefetch `dense` and `bm25` (50 each, setting), fuse with Qdrant's Reciprocal Rank Fusion, return the top 20 (setting) with payload and dense vectors. The tenant filter is always applied.

## Alternatives considered
- App-side RRF over two queries: two round trips, same result. Rejected.
- App-side weighted score fusion (per-source weights): scores on different scales need tuning; no evaluation set yet. Rejected for now; revisit with the evaluation milestone.

## Consequences
- RRF parameters are Qdrant's defaults; per-source weighting is not available without app-side fusion.
- Needs Qdrant ≥ 1.10 (pinned v1.20.3, D-0068).
