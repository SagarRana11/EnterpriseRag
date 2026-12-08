# Progress

## Current state
Phase: Phase 1, roadmap step 3 (Ingestion core): spec 003 Approved (D-0041), core memory cap 10 GiB (D-0044)
Active spec: [003-ingestion-core](specs/003-ingestion-core/spec.md) Approved (D-0041); [004-frontend-auth](../../RAG_FRONTEND/.project/specs/004-frontend-auth/spec.md) (frontend records live in RAG_FRONTEND/.project) Approved (D-0049), tasks 001..003 done, awaiting owner confirmation; 002 Implemented (D-0036)
Active milestone: Ingestion core (branch `feat/ingestion-core`, from feat/auth); Auth done on feat/auth (pushed, not merged); Foundation on feat/foundation
Active task: Ingestion/gdrive-connector/011 [ ] (001..010 done; 010 uncommitted, awaiting owner approval to commit)
Blockers: none. Worker 3g + max_jobs=1, measured (D-0055, TD-0023 resolved).
Open decisions: /health per-dependency timeout (2 s default, TBD); graph extraction approach (ADR-0003); citation visibility (D-0006); Whisper hosted vs local; BM25 index persistence; RRF/fusion parameters; GCP services (Phase 5, D-0032); cache threshold/TTL/vector mechanism (Phase 5, D-0018, D-0032); Qdrant tenant isolation approach (Phase 2 ADR, D-0032); compliance
Next action: owner: approve commit of Ingestion/pii-redaction/010 (other session's uncommitted D-0054 batching edits to constitution/workflow/template are separate); then Ingestion/gdrive-connector/011. Owner also: confirm spec 004 Implemented after a live sign-in; decide TD-0030. Open: TD-0024 (integration red), TD-0027 rest. Owner also: push feat/foundation, add RAG_FRONTEND remote, confirm first CI run (TD-0017); align .env with .env.example (stack cannot start). Disposable `ragint` stack is running (postgres, redis, minio, clamav, qdrant, neo4j).

## Session log (newest first, keep last 5)
### 2026-12-08 (session 13, cont. 2)
Done: committed 009 (23fd57e). Ingestion/pii-redaction/010: Presidio adapter, pipeline wiring; owner decisions D-0051 (identifier types only), D-0052 (spaCy sm, keep UUID/MAC), D-0053 (single-job worker in Phase 1, per-step queues/Postgres queue → Phase 2 ADR), D-0055 (worker 3g, max_jobs=1, models in image). Found Docling models missing from image (L-0017). Pruned Docker build cache (owner-approved, 17.4 GB). TD-0023 resolved; TD-0033 new. Evaluator 2 rounds.
Tests run: make verify exit 0 (unit 358); verify-integration 51 passed, 1 failed (TD-0024); container e2e upload → ready, worker peak 1370 MiB.
Files modified: backend/app/modules/ingestion/{redaction,pipeline,jobs}.py, app/worker.py, Dockerfile, pyproject.toml, uv.lock, docker-compose.yml, tests, docs/getting-started.md, .project/{decisions,TECHNICAL_DEBT,LEARNINGS,progress}.md, specs/003/tasks.md

### 2026-12-08 (session 13, cont.)
Done: committed 008 (4631ea9) and spec 004 in RAG_FRONTEND (20fce72, branch feat/frontend-auth). Ingestion/injection-quarantine/009: heuristic detector, quarantine in pipeline, Admin quarantine-decision route; D-0050 (reject keeps original), TD-0032. Evaluator 2 rounds: 1 major fixed, round 2 clean.
Tests run: make verify exit 0; verify-integration 50 passed, 1 failed pre-existing (TD-0024).
Files modified: backend/app/modules/ingestion/{scanners,pipeline,jobs,service,api,schemas,repository}.py, tests (unit injection/pipeline/api, fakes, live pipeline), .project/{decisions,TECHNICAL_DEBT,progress}.md, specs/003/tasks.md

### 2026-12-07 (session 13)
Done: moved frontend records out of RAG_PROJ per owner (spec 004, D-0048/D-0049, TD-0029, L-0015, sign-in docs → RAG_FRONTEND/.project + gettingStarted.md; prettier on them). Ingestion/pipeline-job/008: pipeline.py + jobs.py (ingest job, sweep cron), worker registration, PipelineRepository; TD-0025 resolved, TD-0027 in progress, TD-0031 new, L-0016. Evaluator 2 rounds: 1 major fixed (attempts counted before parse), round 2 clean.
Tests run: make verify exit 0 (unit 325, frontend 52); verify-integration on ragint (.env.example) 49 passed, 1 failed pre-existing (TD-0024).
Files modified: backend/app/modules/ingestion/{pipeline,jobs,repository}.py, app/worker.py, tests/unit/{test_ingestion_pipeline,test_worker,ingestion_fakes}.py, tests/integration/test_ingestion_pipeline_live.py, .project/{LEARNINGS,TECHNICAL_DEBT,progress}.md, specs/003/tasks.md

### 2026-12-07 (session 12)
Done: committed Ingestion/parsing/007 (98b9d57). Spec 004 Frontend authentication drafted, approved (D-0048 httpOnly refresh cookie via Next.js proxy, D-0049 CSS Modules + accept cross-tab race), plan + tasks; WebAuth/001..003 built in RAG_FRONTEND (proxy routes, session provider, /login, change-password gate, landing page). Evaluator: 1 blocker (open redirect) + 1 major (logout not revoking with stale token) + 3 minors fixed. TD-0029, TD-0030, L-0015.
Tests run: make check-frontend exit 0 (52 tests, build, audit 0). make verify exit 2 only on ruff format of backend ingestion/repository.py, which belongs to uncommitted 008 work outside this session. Live sign-in not run (.env missing MINIO_ROOT_PASSWORD etc.).
Files modified: RAG_FRONTEND app/api/auth/*, app/login/*, app/{page,layout}.tsx, components/auth/*, lib/auth/*, vitest.config.ts; RAG_FRONTEND .project/{decisions,TECHNICAL_DEBT,LEARNINGS}.md, .project/specs/004-frontend-auth/*, gettingStarted.md (moved out of RAG_PROJ per owner, session 13); here progress.md, TECHNICAL_DEBT.md (TD-0030, backend-side)

### 2026-12-07 (session 11)
Done: Ingestion/compose-budget/001: owner raised core cap to 8 GiB (D-0042); MinIO to core (256m), ClamAV clamav-debian:1.5.5 (1536m), worker 2g; peaks measured (ClamAV 1.07 GiB, MinIO 256 MiB, 0 OOM); TD-0023, L-0012. Evaluator: 0 blocker/major, 3 minors fixed. Committed f1d7d68. Ingestion/deps-and-settings/002: approved deps + D-0043 (own clamd client, en_core_web_lg, CPU torch), ingestion settings, cap 10 GiB (D-0044), Dockerfile uv cache mount (image 7.25 → 4.05 GB). Evaluator: 0 blocker/major, 3 minors fixed.
Committed 1a55dab. Ingestion/schema-migration/003: ingestion models + alembic 0003 (4 tables, no FKs to auth, C-ARCH-1); TD-0024 found (worker integration test 401). Evaluator: 0 blocker/major, 1 minor fixed. Committed 6654e63. Ingestion/object-store/004: S3ObjectStore + fake, tenant key layout, bounded streaming upload (~33 MiB peak at 48/128 MiB, L-0013). Evaluator: 0 blocker/major, 3 minors fixed. Committed 62e1222. Ingestion/upload-api/005: /documents Admin API (upload, versions, dedupe, list/get, streamed download, soft delete, retry), validation, python-multipart + enqueue policy (D-0045), dedupe rule (D-0046); TD-0025, TD-0026, L-0014. Evaluator: 2 majors + 4 minors fixed. Committed 400a3a1. Ingestion/malware-scan/006: own clamd INSTREAM client + scan_version (reject, event, delete), clamd StreamMaxLength 60M, loopback port 3310; TD-0027. Evaluator: 2 majors + 1 minor fixed. Committed 6fb0d3b. Ingestion/parsing/007 started: fixtures generated (9 files < 200 KB, incl. scanned PDF); first Docling run failed, disk full (owner freed Docker images, 6.4 GB free); paused by owner.
Tests run: make verify exit 0 (unit 288); verify-integration 44 passed, 1 failed pre-existing (TD-0024); alembic check clean; image smoke import ok.
Files modified: docker-compose.yml, scripts/check-compose.py, Makefile, AGENTS.md, .env.example, docs/getting-started.md, backend/tests/unit/{test_compose_budget,test_config}.py, .project/{decisions,LEARNINGS,TECHNICAL_DEBT,progress}.md, specs 001/003
