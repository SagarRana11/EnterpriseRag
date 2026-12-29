# Plan: Chunking phase 2 and eval baseline fixes (CK2)

## Technical approach
Find each cause first, then fix it. Two tracks run in parallel (owner instruction, D-0145):
- **Track A**: diagnosis and the fixes for the reranker, the redactions and the table check.
- **Track B**: contextual chunking.

Semantic chunking follows track B. The closing eval run re-indexes and saves a new baseline. See [hld.md](hld.md).

## Affected modules
- `core/ai/rerank.py`: logs the failure cause, retries once on 429.
- `core/config.py`: new settings `rerank_retry_budget_s`, `chunk_context_enabled`, `chunk_context_max_tokens`, `chunker_version`. Tuned setting: `rerank_timeout_s`.
- `core/guardrails/pii.py`: fixes only the false redactions that remain.
- `modules/chunking`: new internal `contextualizer.py`. `indexer.py` embeds blurb + text and writes `context` to the payload. `chunker.py` gains semantic boundaries. `models.py` and `repository.py` gain `chunker_version`. `sweep.py` picks up outdated chunker versions.
- `modules/retrieval`: no contract change. Reranking on blurb + text is optional, decided by an A/B.
- fintech-eval (separate repo): the `table_header_kept` check.

## Architecture changes (ADR links)
None. The `LLM` port is reused (C-ARCH-3). The module seams are unchanged (C-ARCH-1).

## Database changes
Alembic migration: `chunk_index_state.chunker_version int not null default 1`.

## API / contract changes
The Qdrant payload gains a `context` field. Neither the HTTP API nor the SSE events change.

## Integration points
- The LLM provider is the existing one. The model is TBD - Requires confirmation (the default is the configured `llm_model`).
- Cohere rerank.
- fintech-eval.

## Implementation sequence
See [tasks.md](tasks.md):
- Batch B1 (track A): tasks 001-003.
- Batch B2 (track B): tasks 004-005.
- Batch B3: task 006 (semantic chunking), then task 007 (re-index, eval and baseline).

## Testing strategy
- Unit tests: retry and logging with an httpx MockTransport; the contextualizer with a fake LLM, including the fallback; the indexer payload; the chunker's semantic boundaries.
- Integration tests: index against real Qdrant and Postgres with a faked LLM; the migration.
- Eval: fintech-eval with `--pace 7` after each batch.

## Risks and trade-offs
- **LLM cost and ingest time:** one call per chunk. Measured (NFR-CK2-02); `chunk_context_enabled` can turn it off.
- **Re-indexing the corpus:** done by the sweep with `max_jobs=1`.
- **Retry latency:** the retry is bounded by the budget (NFR-CK2-01).
