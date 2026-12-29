# HLD: Chunking phase 2 and eval baseline fixes (CK2)

Spec: [spec.md](spec.md) (Draft) · Plan: [plan.md](plan.md) · Diagram: [hld.html](hld.html)
Roadmap step 11 (Chunking phase 2: semantic + contextual), plus the four issues from the fintech-eval baseline run (2026-12-22). Interview: D-0144.

## Concept
The fintech-eval baseline found four problems: rerank degraded on 9 of 60 searches, three false redactions, `table_header_kept` at 0.000, and weak paraphrase retrieval (recall@5 0.57, MRR 0.59). This spec fixes them in one place, diagnose first: each issue starts with a task that confirms the cause before any fix. The paraphrase fix is roadmap step 11: every chunk gets a short LLM-written blurb that places it in its document (contextual retrieval). The blurb is prepended to the text that is embedded and BM25-encoded, so a query such as "boss wants me to drop a report" can match a chunk about a manager asking to withdraw a filing. Display text and citations stay unchanged. At the end the eval is run again and a new baseline is saved.

## Architecture
- **`core/ai/rerank.py`** (`CohereReranker`). Logs the failure cause (timeout, 429, other status) at info level with a counter, instead of debug only. On 429 it retries once, honouring `Retry-After` while the search budget allows. If timeouts are the cause, `rerank_timeout_s` is raised to the measured p95, recorded in a new decision that supersedes D-0084's 0.6 s. The caller still degrades to the fused order (FR-RET-08).
- **`core/guardrails/pii.py`**. No planned change. The eval is re-run with the uncommitted D-0138 fixes first. Only false redactions that remain get a fix plus a regression fixture.
- **Module `chunking`**. Still exposes only `service.py` and `schemas.py` (C-ARCH-1).
  - `chunker` (pure) adds semantic boundaries inside a section. Method: TBD - Requires confirmation (see open questions).
  - New internal `contextualizer`: given the document and one chunk, it returns a 50-100 token blurb through the existing `LLM` port (`core/ai/llm.py`, C-ARCH-3). The document prefix is sent once per document so provider prompt caching can apply.
  - `indexer` embeds and BM25-encodes `context + "\n\n" + chunk.text`, and stores `text` and `context` as separate payload fields.
- **Jobs and sweeps** (MD-1..MD-11). No new job: contextualizing runs inside `index_document`. An LLM failure falls back to the heading-path context, so the chunk is still indexed, and the fallback count is recorded on the trace. A one-off re-index of existing documents runs through `POST /documents/{id}/reindex` or the sweep (target version unchanged, so a `chunker_version` bump marks rows outdated).
- **fintech-eval (separate repo, not backend code)**. The `table_header_kept` check reads line 2 only. Since D-0138 the context line comes first, so the `|---|` row moves down and the check always misses. After one table chunk is checked by eye, the check changes to look for the separator row anywhere after the context. Runs use `--pace 7` while the Cohere key is limited to 10 calls/min.

## Data flow
1. A version becomes active, which enqueues `index_document` (unchanged).
2. The worker reads the parsed output and chunks it: sections, then semantic boundaries, then the token limit (512, overlap 64).
3. For each chunk, the contextualizer calls the LLM with the document and the chunk and gets a blurb. If the call fails, the heading path is used instead.
4. Dense and sparse vectors are made from blurb + chunk. Points are upserted to Qdrant with payload `text`, `context`, `section` and pages.
5. Search is unchanged: hybrid search, fusion, then rerank on `text` (the reranker sees blurb + text: TBD - Requires confirmation).
6. Postgres `chunk_index_state` gains `chunker_version`, which triggers re-index of old points.

## Key decisions
- One spec for step 11 and all four eval issues, each starting with diagnosis (D-0144).
- Contextual blurb from the LLM per chunk, with the whole document sent and cached. Chosen over a heading path only, which is too weak for paraphrase.
- Rerank fix: log the cause, retry once on 429, and set the timeout from measurement. Rejected: a client-side token bucket (it queues searches under load), and pacing the eval only (it would hide timeouts).
- Redaction: re-run the eval first and fix only what is left.
- No hard numeric targets: success means improvement over the 2026-12-22 baseline, with each figure recorded (owner choice).

## Risks and open questions
- Cost and latency: one LLM call per chunk at ingest. Cost per 100 pages: TBD - Requires confirmation, measured in the contextual task.
- Re-indexing the whole corpus once: run as a sweep with `max_jobs=1`.
- Semantic chunking method (embedding-similarity breakpoints compared with structure only): TBD - Requires confirmation.
- Whether the reranker scores blurb + text or text only: TBD, decided by the eval A/B.
- Whether the 9 degraded searches came from 429s or from timeouts: answered by the first diagnose task.
