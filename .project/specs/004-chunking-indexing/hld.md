# HLD: Chunking and indexing, phase 1 (CHK)

Spec: [spec.md](spec.md) (Approved, D-0065) · Plan: [plan.md](plan.md) · Diagram: [hld.html](hld.html)
Written retroactively at Chunking/007 (tasks 001–006 done) by the Planner (ADR-0007, D-0072).

## Concept
Ingestion leaves one active, PII-redacted `parsed.json` per document. Chunking turns it into searchable pieces: split by section, then recursively, to ≤512 tokens (64 overlap). Each piece gets a dense vector (OpenAI `text-embedding-3-small`) and a sparse BM25 vector (FastEmbed), stored as one Qdrant point. Only the active version of a live document stays in the index. Retrieval (milestone 5) searches these points.

## Architecture
- **Module `chunking`** (new, ADR-0001). Public seam: `service.py`, `schemas.py`. Internal: `chunker` (pure), `indexer` (job logic, Arq-free), `jobs` (Arq wrappers), `sweep`, `repository` + `models` (`chunk_index_state` table), `api` (re-index route).
- **Ports and adapters** (C-ARCH-3): `Embedder` → OpenAI; `SparseEncoder` → FastEmbed `Qdrant/bm25`; `VectorStore` → Qdrant collection `chunks` (`dense` 1536 cosine + sparse `bm25` IDF, payload indexes `tenant_id`, `document_id`, `version_id`).
- **Ingestion ↔ chunking, with no import cycle.** Ingestion defines two Protocols in `ingestion/notify.py` (re-exported by `ingestion.service`), and chunking implements them:
  - `IndexNotifier` (`document_activated`, `document_deleted`), implemented as `ArqIndexNotifier`.
  - `IndexStatusReader`, used by `GET /documents/{id}`.

  Chunking reads ingestion only through `IngestionReader`. `main.py` and `worker.py` do the wiring.
- **Jobs**: `index_document` and `unindex_document`, one per document (job id `index:{document_id}`). The sweep cron runs every `INDEX_SWEEP_MINUTES`.

## Data flow
1. A version becomes active (pipeline or quarantine approval). After the commit, ingestion calls `IndexNotifier.document_activated`, which enqueues `index_document`.
2. The worker:
   1. Sets the state to `indexing`.
   2. Reads the active parsed output.
   3. Chunks it, then gets dense and sparse vectors.
   4. Upserts the points (id `uuid5(version_id, chunk_index)`, so it is idempotent).
   5. Re-checks the active version.
   6. Marks the state `indexed`.
   7. Deletes older versions' points. If this cleanup fails it is retried; the state stays `indexed` with cleanup pending.
3. On delete, `document_deleted` enqueues `unindex_document`, which deletes the points filtered by tenant and document.
4. Errors are retried after 10, 20 and 40 s, then the state becomes `failed`. The old chunks stay searchable, and an Admin can retry with `POST /documents/{id}/reindex`.
5. The sweep re-enqueues missed, outdated and stuck (>30 min) documents, and unindexes deleted ones.
6. Storage: Postgres holds `chunk_index_state` (status, indexed/target version, chunk_count, error, attempts). Qdrant holds the points and their payload (FR-CHK-04).

## Key decisions
- Sparse vectors in Qdrant, not `rank_bm25` (ADR-0005, D-0063). FastEmbed bm25 with IDF (D-0068).
- Write new chunks first, then delete old: never a zero-chunk gap. Both versions are briefly visible during the swap (FR-CHK-06).
- One collection with a tenant payload index. Collection per tenant is deferred to a Phase 2 ADR (D-0032).
- Rejected: ingestion importing chunking (would create a cycle); the TD-0039 refactor inside 004 (it will be a separate change).

## Remaining work
- **007**: finish the drafted API. Change its tests to HTTP seams against real Postgres and Redis (D-0071), and show `cleanup pending` without treating it as an error.
- **008**: e2e for all formats, with only OpenAI faked. Add an Embedder contract suite whose real-OpenAI half is skipped without a key. Use the real `ArqIndexNotifier`.
- **Then**: the Diagrammer draws the module diagrams and a snapshot, you confirm `Implemented`, and `plan-feature` starts for milestone 5.

## Risks and open questions
- TD-0038: an event can be dropped during a running job. The sweep closes it within 5 min. Left open.
- TD-0039 and TD-0040: the module-rules refactor comes right after 008, as its own change.
- OpenAI cost and rate limits: batches of 100, `max_jobs=1`.
