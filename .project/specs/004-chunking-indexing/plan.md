# Plan: Chunking and indexing, phase 1 (CHK)

## Technical approach
New module `app/modules/chunking` (ADR-0001): `service.py`, `schemas.py` (public), internal `models.py`, `repository.py`, `chunker.py`, `embedding.py`, `sparse.py`, `vectorstore.py`, `jobs.py`, `api.py`. Reads ingestion only via `ingestion.service.IngestionReader` and `ingestion.schemas` (NFR-CHK-05).

Adapters (C-ARCH-3), Protocol + real + fake each:
- `Embedder`: OpenAI `text-embedding-3-small` via `openai` SDK, batches of ≤100 (NFR-CHK-03).
- `SparseEncoder`: FastEmbed `Qdrant/bm25` (D-0066); Qdrant collection uses the IDF modifier on the sparse vector.
- `VectorStore`: `qdrant-client` async; one collection `chunks` (named vectors `dense` 1536 cosine, sparse `bm25` IDF), payload indexes on `tenant_id`, `document_id`, `version_id` (keyword). Every filter includes `tenant_id` (NFR-CHK-01).

Chunker (pure, `chunker.py`): group `ParsedDocument.elements` by `section`; heading text prefixes its section; recursive split paragraph → sentence → word → hard token split; 512 tokens / 64 overlap via `tiktoken` `cl100k_base` (FR-CHK-03); tables: one chunk if ≤512, else split by rows with header row repeated. Page range from element pages.

Job `index_document(tenant_id, document_id)` (Arq, `_job_id` per document so duplicates collapse):
1. state → `indexing`; `get_active_parsed` (None → `failed` "parsed output unavailable"; document gone → unindex path).
2. chunk → embed + sparse → upsert points, id `uuid5(version_id, chunk_index)` (NFR-CHK-02).
3. Re-read active version: changed → delete this version's points, re-enqueue, end (stale edge case). Deleted → delete all doc points.
4. Delete doc points where `version_id != new` (FR-CHK-06); state `indexed`, `indexed_version_id`, `chunk_count`.
Errors: embedding/Qdrant → Arq retry 10/20/40 s (FR-CHK-08), then `failed` + safe message; old points untouched. Qdrant down at start → state stays `pending`, sweep retries.

Job `unindex_document(tenant_id, document_id)`: delete by filter (tenant, document); state removed or `pending` with chunk_count 0.

Sweep cron (FR-CHK-11, every 5 min): compares ingestion active versions (`list_ready_versions` + reader) against `chunk_index_state`; re-enqueues mismatches, stuck `pending`/`indexing` > 30 min, deleted docs with state rows.

Ingestion hooks (FR-CHK-01/02): ingestion gets an `IndexNotifier` Protocol (in `ingestion.service`) with `document_activated` / `document_deleted`; implemented in chunking as an Arq enqueuer and wired in `worker.py` / `main.py`. Ingestion does not import chunking (no module cycle; C-ARCH-1).

Document detail (FR-CHK-09): ingestion `GET /documents/{id}` takes an injected `IndexStatusReader` Protocol (from `ingestion.service`), implemented by `chunking.service`, wired in `main.py`; fields `index_status`, `indexed_version`, `chunk_count` added to `DocumentOut` (null when no state).

## Affected modules
`chunking` (new); `ingestion` (two Protocols, hook calls in pipeline activation, quarantine approve, delete; detail fields); `core/config.py`; `main.py`, `worker.py` (wiring, jobs, cron); `docker-compose.yml` (Qdrant pin, worker env); `.env.example`; `docs/getting-started.md`.

## Architecture changes (ADR links)
None beyond [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md), [ADR-0002](../../../docs/adr/0002-hybrid-retrieval.md), [ADR-0005](../../../docs/adr/0005-keyword-index-qdrant-sparse.md). Collection layout: single collection + tenant payload index (Phase 2 ADR may change it, D-0032).

## Database changes
Revision `0005_chunk_index`: table `chunk_index_state` (tenant_id, document_id PK part, status, indexed_version_id, target_version_id, chunk_count, error, attempts, updated_at). No FK into ingestion tables (keeps module splittable). Downgrade drops it (new table only).

## API / contract changes
- `GET /documents/{id}`: + `index_status`, `indexed_version`, `chunk_count` (FR-CHK-09).
- `POST /documents/{id}/reindex` (Admin): 202, 404 unknown, 409 no active version (FR-CHK-10). Lives in chunking `api.py`.
- `chunking.service`: `COLLECTION`, `ChunkPayload` model, `IndexStatus` read (FR-CHK-12).

## Settings (new, `.env.example`)
`OPENAI_API_KEY` (SecretStr, required for live embedding), `EMBED_MODEL=text-embedding-3-small`, `EMBED_DIM=1536`, `EMBED_BATCH=100`, `QDRANT_COLLECTION=chunks`, `CHUNK_TOKENS=512`, `CHUNK_OVERLAP=64`, `INDEX_MAX_RETRIES=3`, `INDEX_SWEEP_MINUTES=5`.

## Integration points
Qdrant v1.20.3 (D-0066); OpenAI embeddings API; Arq/Redis; Postgres; ingestion `IngestionReader`.

## Implementation sequence
001 → 002 → 003 (B1) → 004 → 005 → 006 (B2) → 007 → 008 (B3).

## Testing strategy
Unit: chunker (token limits, sections, tables, long word, empty), fakes for Embedder/Sparse/VectorStore, job swap/stale/delete/retry paths, API 403/409/202. Integration: real Qdrant (collection, sparse IDF, tenant filter, idempotent upsert), real FastEmbed, fake Embedder (CI has no OpenAI key, AC-CHK-01); e2e all 9 fixture formats through ingest → index. AC IDs in test names.

## Risks and trade-offs
- FastEmbed downloads its bm25 model on first use: bake into worker image like Docling (L-0017); small (stopwords/stemmer), memory impact checked in task 001 against worker 3g.
- Swap window shows both versions briefly (accepted in FR-CHK-06).
- OpenAI cost/limits: batch 100, `max_jobs=1` (D-0053); rate-limit errors follow retry path.
- Ingestion ↔ chunking dependency direction handled by Protocols to avoid a cycle.
