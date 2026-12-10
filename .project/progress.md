# Progress

## Current state
Phase: Phase 1, roadmap step 3 (Ingestion core) done: spec 003 Implemented (D-0061); next roadmap step 4
Active spec: [004-chunking-indexing](specs/004-chunking-indexing/spec.md) Approved (D-0065); 003 Implemented; [004-frontend-auth](../../RAG_FRONTEND/.project/specs/004-frontend-auth/spec.md) (frontend records live in RAG_FRONTEND/.project) Approved (D-0049), tasks 001..003 done, awaiting owner confirmation; 002 Implemented (D-0036)
Active milestone: Ingestion core (branch `feat/ingestion-core`, from feat/auth); Auth done on feat/auth (pushed, not merged); Foundation on feat/foundation
Active task: spec 004 batch B3: Chunking/007 implemented + seam tests (test_chunking_api_live 4 passed, fake unit tests removed), uncommitted, awaiting batch Evaluator after 008; next 008
Blockers: none. Worker 3g + max_jobs=1, measured (D-0055, TD-0023 resolved).
Open decisions: /health per-dependency timeout (2 s default, TBD); graph extraction approach (ADR-0003); citation visibility (D-0006); Whisper hosted vs local; BM25 index persistence; RRF/fusion parameters; GCP services (Phase 5, D-0032); cache threshold/TTL/vector mechanism (Phase 5, D-0018, D-0032); Qdrant tenant isolation approach (Phase 2 ADR, D-0032); compliance
Next action: ADR-0006 Accepted and D-0070 refactor committed (91cc993, D-0074). Then finish Chunking/007, 008; then TD-0039, TD-0040. Owner: approve commits of 014 + specs/ADR docs (RAG_PROJ) and WebUpload/001..003 (RAG_FRONTEND). Spec 004 approved (D-0065), plan/tasks in progress elsewhere. Frontend spec 005 (Drive admin page, D-0059) uncommitted in RAG_FRONTEND, prettier fails on 4 files there. Owner also: manual Drive connect check with a test Google project (TD-0035); confirm spec 004 Implemented after a live sign-in; decide TD-0030. Open: TD-0027 rest, TD-0034, TD-0037. Owner also: push feat/foundation, add RAG_FRONTEND remote, confirm first CI run (TD-0017). Integration tests use the owner's `enterpriserag` stack (D-0058); no `ragint`.

## Session log (newest first, keep last 5)
### 2026-12-09 (session 15)
Done: committed 011 (3080985, staged set only) and 013 (383f3cf). Ingestion/service-interface/012: public `IngestionReader` (get_active_parsed, list_ready_versions keyset + overlap contract), e2e live test all 9 formats; Evaluator 2 rounds (3 majors fixed or documented, PASS); TD-0036, TD-0037, L-0019. Owner DB wiped by integration and re-upgraded to 0004 (D-0058). Then fixed integration tests: TD-0024 (worker test Admin JWT), TD-0036 (Langfuse `users` table match; health test needs migrated schema); verify-integration 55 passed (7d27e60). Spec 003 Implemented (D-0061). Drive picker (D-0060) logged as Ingestion/gdrive-picker/013 (id 011a rejected by check-trace); Evaluator 1 round, 0 blocker/major, minors fixed (Arq job dedupe, 422 on bad ids, tests, docstring).
Tests run: unit gdrive 51 passed; make verify backend steps pass (unit 419); verify-integration 52 passed, 3 failed (TD-0024, TD-0036, also without 012), check-frontend fails on RAG_FRONTEND prettier (spec 005 work, not this session).
Files modified: backend/app/modules/ingestion/{api,connectors,gdrive,jobs,schemas}.py, tests/unit/{test_ingestion_gdrive,test_ingestion_gdrive_api,ingestion_fakes,test_ingestion_pipeline,test_worker}.py, .project/{decisions,progress,TECHNICAL_DEBT,LEARNINGS}.md, specs/003/tasks.md; 012: ingestion/{service,schemas,repository}.py, tests/unit/test_ingestion_read.py, tests/integration/test_ingestion_e2e_live.py, docs/getting-started.md
### 2026-12-08 (session 14)
Done: committed 010 (a563649) and D-0054 batching docs (2ba6c7b). Ingestion/gdrive-connector/011: Drive adapters, connector service + sync, routes, Arq sync job + poll cron, alembic 0004; owner decisions D-0056 (OAuth state, scope, walk, sync job), D-0057 (public callback), D-0058 (integration on owner stack). Evaluator 2 rounds, all majors fixed or logged (TD-0034). TD-0034, TD-0035, L-0018. ragint stack used once then removed; owner stack restored, DB upgraded to 0004, /health ok.
Tests run: make verify exit 0 (unit 403); verify-integration (ragint) 53 passed, 1 failed pre-existing (TD-0024).
Files modified: backend/app/modules/ingestion/{gdrive,connectors,api,jobs,repository,service,models,schemas}.py, alembic 0004, core/config.py, main.py, .env.example, tests (unit gdrive, gdrive_api, fakes, auth_guard, worker, pipeline; integration gdrive_live, migrations), docs/getting-started.md, .project/{decisions,TECHNICAL_DEBT,LEARNINGS,progress}.md, specs/003/tasks.md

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
