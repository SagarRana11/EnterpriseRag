# Tasks: Chunking and indexing, phase 1 (CHK)

Task IDs: `Milestone/task-name/NNN` (D-0023).

Batches: tasks sharing `Batch:` get one Evaluator pass, one `make verify-integration` and one commit (D-0054).

Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked (give reason).

- [x] Chunking/deps-and-settings/001 Deps (D-0068), settings, Qdrant pin, FastEmbed model in image
  - Covers: FR-CHK-05, NFR-CHK-03
  - Depends on: -
  - Batch: B1
  - Output: backend/pyproject.toml, uv.lock, core/config.py, .env.example, docker-compose.yml (qdrant v1.20.3, worker env), backend/Dockerfile, docs/getting-started.md, TD-0008 resolved, unit settings tests
  - Verify: make verify
  - Evidence: 2026-12-09. Deps (D-0068): qdrant-client 1.20.0, openai 3.66.0, tiktoken 0.14.0, fastembed 0.9.1 (pulls onnxruntime 1.32.0; downgrades huggingface-hub 2.6→1.33, transformers 5.26→5.24.1, Docling parse/e2e live tests still pass). Settings OPENAI_API_KEY (optional SecretStr, blank = unset), EMBED_MODEL/DIM/BATCH (≤2048), QDRANT_COLLECTION, CHUNK_TOKENS/OVERLAP (overlap < tokens), INDEX_MAX_RETRIES, INDEX_SWEEP_MINUTES; .env.example + Compose env. Qdrant pinned v1.20.3 (TD-0008 resolved). Dockerfile bakes tiktoken cl100k_base + FastEmbed Qdrant/bm25: image built, both load offline as non-root, 126 MiB RSS. test_chunking_settings 9 passed.
- [x] Chunking/index-state/002 Module skeleton, `chunk_index_state` model, migration 0005, repository
  - Covers: FR-CHK-07, NFR-CHK-05
  - Depends on: Chunking/deps-and-settings/001
  - Batch: B1
  - Output: app/modules/chunking/{__init__,models,repository,schemas,service}.py, alembic 0005, unit + migration tests
  - Verify: make verify
  - Evidence: 2026-12-09. Module chunking (`__init__`, schemas IndexStatus/IndexState, service placeholder, models ChunkIndexState, repository Protocol + Sql impl, tenant-filtered; `stuck()` cross-tenant for sweep). Alembic 0005_chunk_index (new table + tenant index, CHECKs on status/chunk_count/attempts, no FKs; downgrade drops it). Unit test_chunking_state 5 passed (incl. AST check chunking imports other modules only via service/schemas); live test_chunking_schema_live 6 + migrations passed.
- [x] Chunking/chunker/003 Structure-aware recursive chunker
  - Covers: FR-CHK-03, FR-CHK-04
  - Depends on: Chunking/index-state/002
  - Batch: B1
  - Output: chunking/chunker.py, tests/unit/test_chunking_chunker.py
  - Verify: cd backend && uv run pytest tests/unit -k fr_chk_03
  - Evidence: 2026-12-09. chunker.py pure: section groups, recursive split paragraph→line→sentence→word→token windows (no split multi-byte chars), greedy pack ≤512 with ≤64 overlap in whole pieces, tables whole or by rows with header repeated (row parts checked with header). test_chunking_chunker 18 passed (limits, overlap, sections, tables, pages, empty, long word, CJK/emoji, invariants over 4 limit/overlap pairs). B1: make verify backend steps pass (unit 462); verify-integration 61 passed; Evaluator 1 round PASS, 0 blocker/major, 4 minors fixed (U+FFFD in hard split, table first-row check, invariant test, overlap docstring). check-frontend fails on unrelated RAG_FRONTEND prettier.
- [x] Chunking/adapters/004 Embedder, SparseEncoder, VectorStore adapters + fakes; collection bootstrap
  - Covers: FR-CHK-05, FR-CHK-12, NFR-CHK-01, NFR-CHK-02, AC-CHK-05, AC-CHK-06
  - Depends on: Chunking/chunker/003
  - Batch: B2
  - Output: chunking/{embedding,sparse,vectorstore}.py, fakes, unit tests, integration test on real Qdrant
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-10. embedding.py OpenAIEmbedder (batches ≤ EMBED_BATCH, order by index, dim check, SDK retries off, errors → EmbeddingUnavailable "embedding service unavailable", no key → same); sparse.py FastEmbedBm25 (docs + query, thread offload, model cached); vectorstore.py QdrantStore (collection `dense` 1536 cosine + sparse `bm25` IDF, keyword payload indexes tenant_id (is_tenant)/document_id/version_id, dim mismatch refused; every filter tenant+document; point id uuid5(version_id, chunk_index); errors → VectorStoreUnavailable); schemas ChunkPayload (FR-CHK-04/12); fakes. Unit test_chunking_adapters 6 passed; live test_chunking_qdrant_live 4 passed (idempotent upsert AC-CHK-05, tenant isolation AC-CHK-06, version delete, BM25+IDF keyword hit).
- [x] Chunking/index-job/005 `index_document` / `unindex_document` jobs: swap, stale, delete, retry
  - Covers: FR-CHK-02, FR-CHK-06, FR-CHK-08, NFR-CHK-04, AC-CHK-02, AC-CHK-03, AC-CHK-04
  - Depends on: Chunking/adapters/004
  - Batch: B2
  - Output: chunking/jobs.py, worker.py registration, unit tests
  - Verify: make verify
  - Evidence: 2026-12-10. indexer.py (Arq-free): index_document reads active version (new IngestionReader.get_active_version), state indexing, chunk → embed → sparse → upsert, records `indexed` then deletes older versions (FR-CHK-06; cleanup failure keeps `indexed` + CLEANUP_PENDING marker, retried, never `failed`); stale version → delete own points, re-run; deleted mid-run → delete all, state removed; parsed missing → failed "parsed output unavailable"; embedding/Qdrant errors 10/20/40 s then failed, old chunks kept, fresh budget on new trigger. unindex_document. jobs.py Arq wrappers (job ids per document, max_tries 10, collection bootstrap, Qdrant down before work → Retry 30 s); worker registration. Unit test_chunking_indexer 18 passed (AC-CHK-02 no-gap, 03, 04, 05, stale, empty, NFR-CHK-04 no text in logs).
- [x] Chunking/ingestion-hooks/006 Ingestion `IndexNotifier` hooks (activate, approve, delete) + sweep cron
  - Covers: FR-CHK-01, FR-CHK-02, FR-CHK-11, BR-CHK-01, BR-CHK-02, BR-CHK-03, AC-CHK-08
  - Depends on: Chunking/index-job/005
  - Batch: B2
  - Output: ingestion/{service,pipeline,jobs}.py hook calls, chunking enqueuer + sweep, main.py/worker.py wiring, unit tests
  - Verify: make verify
  - Evidence: 2026-12-10. ingestion/notify.py IndexNotifier Protocol + NullNotifier (public via ingestion.service); events after commit from pipeline activation, quarantine approve, delete; failures logged only; `_activate` skips soft-deleted documents. chunking.service ArqIndexNotifier injected by main.py (lazy queue, core.queue.queue_from_state) and worker.py (ingestion imports no chunking). sweep.py plan: missed, outdated, stuck >30 min, cleanup pending → index; states without live doc → unindex; failed on same target skipped; tenants = default + state tenants; cron every INDEX_SWEEP_MINUTES. Unit test_chunking_hooks 8 passed (AC-CHK-08). B2: make verify backend steps pass (unit 497); verify-integration 65 passed; Evaluator 2 rounds: r1 1 major (cleanup failure left two versions) + 3 minors fixed, TD-0038; r2 PASS. check-frontend fails on unrelated RAG_FRONTEND prettier.
- [x] Chunking/api/007 Document detail index fields + Admin re-index route
  - Covers: FR-CHK-09, FR-CHK-10, BR-CHK-04, AC-CHK-07
  - Depends on: Chunking/ingestion-hooks/006
  - Batch: B3
  - Seams (D-0071):
    - HTTP `GET /documents/{id}` (index_status, indexed_version, chunk_count) against real Postgres: catches the ingestion ↔ chunking wiring, field mapping and the cleanup-pending marker not showing as an error; misses Qdrant contents.
    - HTTP `POST /documents/{id}/reindex` against real Postgres and Redis: catches Admin-only (BR-CHK-04), 404 for an unknown or other-tenant document, no active version, job enqueued with the per-document job id; misses the indexing run itself (005, 008).
    - No new fakes of chunking or ingestion code; existing fake-based API unit tests that these cover are removed.
  - Output: chunking/api.py, ingestion `IndexStatusReader` + DocumentOut fields, main.py, unit API tests
  - Note: state.error may hold the CLEANUP_PENDING marker while `indexed`; show it as "cleanup pending", not as an error (B2 Evaluator).
  - Verify: make verify
  - Evidence: tests/integration/test_chunking_api_live.py (4 tests); make verify backend pass (unit 503); make verify-integration 72 passed ×3 before Evaluator minors, not re-run after them (owner, D-0076); Evaluator PASS (D-0076)
- [x] Chunking/e2e/008 End-to-end live test: all formats ingest → index, version swap, delete, tenant isolation
  - Covers: AC-CHK-01, AC-CHK-02, AC-CHK-03, AC-CHK-06
  - Depends on: Chunking/api/007
  - Batch: B3
  - Seams (D-0071):
    - Full stack through the public API (upload → worker → Qdrant), per supported format: catches the real end-to-end path, version swap without a gap, delete removing all chunks, tenant isolation of search payloads; misses retrieval quality (eval suite, C-TST-3).
    - Only external port replaced: OpenAI embeddings, by `FakeEmbedder` (no paid API in CI); BM25 and Qdrant are real. `FakeEmbedder` needs an Embedder contract suite shared with `OpenAIEmbedder` (C-TST-4).
    - The current draft test uses `FakeNotifier` (our own module, C-TST-4): replace it with the real `ArqIndexNotifier` wiring on Redis.
  - Output: tests/integration/test_chunking_e2e_live.py, docs/getting-started.md
  - Verify: make verify && make verify-integration
  - Evidence: tests/integration/test_chunking_e2e_live.py (real API, Redis, ArqIndexNotifier, Qdrant, BM25; FakeEmbedder only); isolated Arq queue (L-0020); make verify-integration 72 passed ×3; Evaluator PASS (D-0076)

- [x] Chunking/embed-local/009 Local embedding provider (Qwen3-Embedding-0.6B on Ollama), switchable to OpenAI
  - Covers: FR-CHK-12, FR-CHK-05
  - Depends on: Chunking/e2e/008
  - Batch: B4
  - Seams (D-0071):
    - Settings: provider, base URL, model, dim defaults and validation (unit).
    - Embedder adapter: client built per provider, SDK retries off (unit).
    - Embedder contract suite against `FakeEmbedder` and the real configured adapter (real one under `verify-integration`, Ollama running).
  - Output: core/config.py, chunking/embedding.py, docker-compose.yml (optional `ollama` profile), .env.example, docs/getting-started.md, tech-stack.md
  - Verify: make verify && make verify-integration
  - Evidence: tests/unit/test_chunking_{settings,adapters,embedder_contract}.py; make verify backend pass (unit 503+); make verify-integration 72 passed incl. real local contract on Ollama qwen3-embedding:0.6b (before 60960c3; owner: no re-run); Evaluator PASS, minors fixed (D-0077)
