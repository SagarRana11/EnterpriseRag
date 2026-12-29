# Tasks: Content tracing (TRC)

Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked.

- [~] Observability/content-trace/001 Content flag, trace helpers, ingest and index spans
  - Covers: FR-TRC-01, FR-TRC-02, FR-TRC-03, FR-TRC-04, FR-TRC-05, FR-TRC-06, FR-TRC-07, FR-TRC-08, AC-TRC-01, AC-TRC-02, AC-TRC-03
  - Depends on: -
  - Seams: core/tracing (TraceClient port, fake recorder); ingestion pipeline and chunking indexer services
  - Output: core/{config,tracing}.py, ingestion/{jobs,parsing,pipeline}.py, chunking/{jobs,indexer}.py, .env.example, docs/getting-started.md, unit tests
  - Verify: make verify; live upload with Langfuse up
  - Evidence: 2026-12-13. core/tracing.py step()/record()/image(), flag + prod guard in config; spans in parsing (docling.convert observations, docling.structure), pipeline (ingest_version root, vision.describe generation, injection_scan, pii_redaction), indexer (index_document root, chunk, embed.dense embedding, embed.sparse, qdrant.upsert). test_content_tracing 6 passed; make verify backend 580 passed, ruff/mypy/pip-audit clean; check-frontend fails on RAG_FRONTEND prettier (pre-existing). Pending: live upload with Langfuse up, Evaluator.
- [~] Observability/content-trace/002 Input, output and purpose on every span
  - Covers: FR-TRC-09, FR-TRC-10, AC-TRC-04
  - Depends on: Observability/content-trace/001
  - Seams: core/tracing (TraceClient port, fake recorder); SearchService, GuardrailsService, ingestion pipeline and chunking indexer services
  - Output: core/{tracing,trace_about}.py, retrieval/{service,telemetry}.py, guardrails/{service,telemetry}.py, chunking/indexer.py, ingestion/{pipeline,parsing}.py, evaluation/experiment.py, tests/unit/test_trace_completeness.py
  - Verify: make verify; live search and chat turn with Langfuse up
  - Evidence: 2026-12-24. test_trace_completeness (AC-TRC-04) passes, including failure paths and the real Langfuse SDK with content off; unit 1063 passed, ruff and mypy clean. Live worker: graph-extraction spans arrive with input, output and metadata.about. Evaluator round 1 FAIL (4 majors: exception text sent with the flag off, inputs missing on failure, empty output when the LLM is down, no purpose on LLM calls without a parent), all fixed with tests. Round 2 PASS, 5 minors: fixed, or logged as TD-0081 and TD-0082. Pending: live chat turn and upload; integration tests not run (owner instruction).
