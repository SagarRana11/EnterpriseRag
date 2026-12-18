# ADR-0009: One Qdrant collection per department

- ID: ADR-0009
- Status: Accepted
- Date: 2026-12-17
- Accepted by / on: sagar rana / 2026-12-18 (D-0129)
- Related specs: [013 Department access](../../.project/specs/013-department-access/spec.md)
- Supersedes / Superseded by: settles the department part of the open Qdrant isolation question in D-0032; builds on [ADR-0005](0005-keyword-index-qdrant-sparse.md) and [ADR-0008](0008-rrf-fusion-qdrant-query-api.md)

## Context
Spec 013 adds departments (Retail Banking, Loans & Credit, Payments, HR, plus the system departments Org-wide and Unassigned). A user may only retrieve from departments they belong to. The owner chose physical separation over a payload filter (D-0126, Q6). Dense and BM25 sparse vectors live in the same Qdrant point (ADR-0005), so splitting the collection splits the keyword index too.

## Problem
How to store and search chunks so that one department's content cannot reach another department's search, and how to search several departments at once.

## Decision
- One collection per department, named `<QDRANT_COLLECTION>_<department uuid hex>` (default `chunks_<hex>`). Named by id, so renaming a department never touches Qdrant.
- Each collection has the same schema as before (dense + `bm25` sparse, payload indexes) plus a `classification` payload field (`public`, `internal`, `confidential`), which is filtered inside the collection.
- A document tagged to several departments is written to each of their collections: embedded once, the same points upserted to each. Changing a document's departments copies stored points (with vectors) and deletes from the departments it left; no re-embedding.
- Search: one Query API call per department in the caller's scope (ADR-0008 fusion inside each collection), run in parallel, then merged in the application by Reciprocal Rank Fusion, one entry per chunk, before rerank and MMR. Each hit carries its `department_id`.
- A department that fails to answer degrades the search (`degraded: ["department"]`); if every department fails the search is unavailable.
- The `access` module asks for a collection when a department is created and a sweep retries it; a department is searchable only once its collection exists.
- The tenant filter stays on every query (BR-RET-01).

## Alternatives considered
- One collection with a `department_ids` payload filter: simpler, one query, no duplicates. Rejected by the owner for v1 (D-0126): a missed filter leaks across departments.
- One shared collection for multi-department documents with a department list: mixes both models; the "a department sees only its own collection" rule no longer holds. Rejected.
- Per-department encryption keys on top: not required now. Rejected for v1.

## Consequences
- Search cost grows with the number of departments in scope. NFR-ACC-01 allows 150 ms p95 over a single-collection search for up to 10 collections. Above about 20 departments, revisit: one collection with a payload filter, or Qdrant tenant-optimised shards.
- Multi-department documents store their chunks once per department.
- Cross-collection RRF is done in the application; scores from different collections are compared by rank only.
- Qdrant keeps per-collection overhead (segments, HNSW graph, payload indexes); memory per collection is measured in task Access/perf-audit/008 (NFR-ACC-04).
- Phase 2 multi-tenancy multiplies collections (tenants × departments); the naming scheme must then include the tenant, or tenants move to payload partitioning.
- The pre-department collection (`chunks`) is copied to Unassigned by a one-off job and kept until the owner approves dropping it.
