# Spec: Chunking and indexing, phase 1

Feature code: CHK
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-09 (D-0065)
Related ADRs: [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md), [ADR-0002](../../../docs/adr/0002-hybrid-retrieval.md), [ADR-0005](../../../docs/adr/0005-keyword-index-qdrant-sparse.md) (Accepted, D-0063)

## Objective
Turn each active document version's parsed output into chunks with dense and sparse vectors in Qdrant (roadmap milestone 4), tenant-ready (D-0032), so that retrieval (milestone 5) can search them. Interview answers: D-0062.

## Problem
Ingestion (spec 003) produces parsed, redacted text per version, but nothing is searchable yet.

## Scope
- New module `chunking` (ADR-0001): reads ingestion only through `ingestion.service.IngestionReader` and `ingestion.schemas`.
- Phase 1 chunking: structure-aware (split by section) and then recursive; tables kept whole when they fit.
- Embedding with OpenAI `text-embedding-3-small` behind an adapter (C-ARCH-3).
- Sparse (BM25-style) vectors in the same Qdrant point (ADR-0005).
- Triggering: an ingestion event when a version becomes active or a document is deleted, plus a sweep.
- Per-document index status, chunk count, and Admin re-index.

## Non-scope
- Retrieval, fusion and reranking (milestone 5).
- Semantic, contextual, table-aware, parent-child and timestamp chunking (milestones 9, 10, 12, 15).
- Embedding cache (Phase 2, D-0018).
- Audio and video (milestone 12).

## Functional requirements
- FR-CHK-01: When a version becomes active (pipeline activation or quarantine approval), ingestion enqueues a per-document `index_document` job (D-0062).
- FR-CHK-02: When a document is soft-deleted, ingestion enqueues an `unindex_document` job that removes all of the document's chunks.
- FR-CHK-03: Chunking splits a `ParsedDocument` first at heading/section boundaries, then recursively (paragraph, sentence, word) to at most 512 tokens with 64 tokens overlap (tokenizer `cl100k_base`). Chunks never cross a section boundary. A table element that fits in 512 tokens is one chunk; a larger table is split by rows, and each part repeats the header row.
- FR-CHK-04: Each chunk stores its payload: `tenant_id`, `document_id`, `version_id`, `version`, `chunk_index`, `text`, `section` (heading path), `page_start`, `page_end` (null when the format has no pages), `kind` (text | table), `source`, `title`, `filename`.
- FR-CHK-05: Each chunk gets a dense vector (`text-embedding-3-small`, 1536-dim) and a sparse BM25-style vector, as named vectors in one Qdrant point (ADR-0005).
- FR-CHK-06: Version swap: the new version's chunks are written first, then the document's chunks from older versions are deleted (D-0062). A search therefore sees at most one complete version of a document, except during the swap itself, when it can see both.
- FR-CHK-07: Index state is kept per document: `pending`, `indexing`, `indexed`, `failed`, plus the indexed `version_id`, `chunk_count`, safe `error` and `attempts`.
- FR-CHK-08: Embedding or Qdrant errors are retried with backoff (3 retries: 10/20/40 s). After that the state is `failed` with a safe message, and the previous version's chunks stay searchable.
- FR-CHK-09: The document detail response (spec 003 `GET /documents/{id}`) includes `index_status`, `indexed_version` and `chunk_count`.
- FR-CHK-10: `POST /documents/{id}/reindex` (Admin) re-enqueues indexing of the active version and returns 202, or 409 when there is no active version.
- FR-CHK-11: A sweep cron re-enqueues documents whose active version differs from the indexed version, documents `pending` or `indexing` for longer than 30 min, and deleted documents that still have chunks.
- FR-CHK-12: `chunking.service` exposes the Qdrant collection name and payload schema for retrieval (milestone 5) as typed models (C-ARCH-2).

## Non-functional requirements
- NFR-CHK-01: Every Qdrant point carries `tenant_id`; every delete and update filters by `tenant_id` and `document_id` (D-0032).
- NFR-CHK-02: Indexing is idempotent: point ids are deterministic (`uuid5(version_id, chunk_index)`), so re-running a job overwrites instead of duplicating.
- NFR-CHK-03: Embedding calls are batched (up to 100 inputs per request) and bounded by a per-job concurrency of 1 in the Phase 1 single-job worker (D-0053).
- NFR-CHK-04: Logs and errors carry ids and counts only, never chunk text (NFR-ING-04).
- NFR-CHK-05: Other modules depend on chunking only via `chunking.service` / `chunking.schemas` (C-ARCH-1).

## Business rules
- BR-CHK-01: Only the active version of a live document is searchable once indexed (FR-ING-04, BR-ING-03).
- BR-CHK-02: Deleted documents leave the index (BR-ING-04).
- BR-CHK-03: Quarantined, rejected and failed versions are never indexed.
- BR-CHK-04: Only Admins can view index status and trigger a re-index (BR-ING-01).

## User scenarios
- Given an uploaded PDF reaches `ready`, When the index job runs, Then the document has `index_status = indexed`, its chunks are in Qdrant with page numbers, and `chunk_count > 0`.
- Given v1 is indexed, When v2 becomes active and is indexed, Then only v2's chunks remain.
- Given OpenAI is down, When v2 indexing exhausts its retries, Then the state is `failed` and v1's chunks are still searchable; an Admin re-index after recovery indexes v2.
- Given an Admin deletes a document, When the unindex job runs, Then no chunk of that document remains.

## Edge cases
- Parsed document with no text (empty file): indexed with `chunk_count = 0`.
- A single word longer than 512 tokens: hard-split by tokens.
- A version activates while an older index job is still running: the job checks the active version before the swap and abandons a stale version (its chunks are deleted).
- The document is deleted during indexing: the job ends by deleting all chunks.
- `get_active_parsed` returns None (parsed.json missing or corrupt): state `failed`, error "parsed output unavailable".

## Error handling
Safe messages only: "embedding service unavailable", "vector store unavailable", "parsed output unavailable". The retry budget follows FR-CHK-08. A Qdrant outage leaves the state at `pending` and the sweep retries, the same pattern as ClamAV-down in spec 003.

## Security and permissions
- The OpenAI key comes from settings only.
- Chunk text is sent to OpenAI for embedding. This is already allowed by D-0002, and PII is redacted before this step (FR-ING-11).
- Admin-only routes (BR-CHK-04).
- Tenant isolation on every Qdrant operation (NFR-CHK-01).

## Acceptance criteria
- AC-CHK-01: A ready document of each supported format is indexed, with chunks within the token limit and with section paths and pages (integration test, real Qdrant; embeddings faked in CI).
- AC-CHK-02: A new active version replaces the old version's chunks, and at no time does a search find zero chunks for the document.
- AC-CHK-03: Deleting a document removes all its chunks.
- AC-CHK-04: An embedding failure retries, then `failed`; the old chunks remain; an Admin re-index succeeds.
- AC-CHK-05: Re-running an index job creates no duplicate points.
- AC-CHK-06: Another tenant's filter sees no chunks; deletes never touch another tenant.
- AC-CHK-07: Non-Admin gets 403 on re-index; document detail shows the index status.
- AC-CHK-08: The sweep re-enqueues stale, missed and deleted-but-indexed documents.

## Amendments
### 2026-12-11: local embedding model (D-0075)
- FR-CHK-12: The dense embedding provider is chosen by setting: `local` (default, Phase 1 for now) embeds with Qwen3-Embedding-0.6B (1024-dim) served by Ollama's OpenAI-compatible API; `openai` embeds with `text-embedding-3-small` (1536-dim). Both go through the same adapter and Embedder contract (C-ARCH-3, C-TST-4). Where FR-CHK-05 and the privacy note name OpenAI and 1536 dims, that now applies only to `openai`. Dimensions never mix in a collection: switching provider needs a new collection and a full re-index.
- With `local`, chunk text does not leave the host for embedding.

- FR-CHK-13 (D-0090, amends FR-CHK-03): A section whose text is under `CHUNK_MIN_SECTION_TOKENS` (default 100, 0 turns it off) merges with the following section when that section has the same parent (sibling or descendant); merging repeats while the group is still under the floor. The merged chunk keeps the first section's path; the absorbed headings stay in the text. Covered by AC-CHK-09.
- AC-CHK-09: Unit: a short section merges into its next sibling or child, never into a section of another parent; with the floor at 0 output is unchanged.
- FR-CHK-14 (D-0093, extends FR-CHK-13): A group made only of sections under the floor also absorbs a following section under the floor of the same parent, and no merge makes a group larger than `CHUNK_TOKENS`. A group merged from siblings takes the longest shared path (the parent heading) as its section. Covered by AC-CHK-10.
- AC-CHK-10: Unit: five short sibling sections after a large table section form one chunk whose section is their parent; the table group does not absorb them.
- FR-CHK-15 (D-0093): With the floor on, a figure element of at least half of `CHUNK_TOKENS` is its own chunk; shorter figures stay with the surrounding text. Covered by AC-CHK-11.
- AC-CHK-11: Unit: a long figure description is a separate chunk between the text before and after it; a short one stays in the text; floor 0 keeps one chunk.
- FR-CHK-16 (D-0096): `GET /documents/{id}/chunks` (Admin only, BR-CHK-04) returns the indexed version's chunks from Qdrant in `chunk_index` order (`chunk_index`, `text`, `section`, `page_start`, `page_end`, `kind`) with `index_status`, `version_id` and `version`; before a version is indexed the list is empty. 404 for a missing or other-tenant document, 503 when Qdrant is unavailable. The upload page's Chunking panel shows these chunks and falls back to its labelled client preview until they exist. Covered by AC-CHK-12.
- AC-CHK-12: Unit: an indexed document lists exactly its stored chunks in order; not-indexed lists none; another tenant gets not found. Integration: the Qdrant scroll returns one version of one tenant in order; the route answers 200/404 and 403 for a non-Admin.

## Dependencies
- Spec 003 (Implemented, D-0061): `IngestionReader`, the version activation and deletion hooks.
- ADR-0005 Accepted (D-0063).
- Live embedding: Ollama with `qwen3-embedding:0.6b` (`local`, D-0075), or an OpenAI API key (`openai`).
- Qdrant version with sparse vectors and the IDF modifier (check in plan).

## Open questions
- Sparse tokenizer (e.g. Qdrant/FastEmbed `bm25`, or our own analyzer): TBD - Requires confirmation in plan 004.
- Collection layout: one collection with a tenant payload index (proposed) or one per tenant: Phase 2 ADR (D-0032).
