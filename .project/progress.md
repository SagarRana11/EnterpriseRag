# Progress

## Current state
Phase: Phase 1, roadmap step 3 (Ingestion core): spec 003 Approved (D-0041), core memory cap 10 GiB (D-0044)
Active spec: [003-ingestion-core](specs/003-ingestion-core/spec.md) Approved (D-0041); 002 Implemented (D-0036)
Active milestone: Ingestion core (branch `feat/ingestion-core`, from feat/auth); Auth done on feat/auth (pushed, not merged); Foundation on feat/foundation
Active task: Ingestion/parsing/007 [ ] (001..006 done)
Blockers: none. Owner: raise Docker Desktop memory to >= 10 GiB (VM now 7.75 GiB). Worker 2g unmeasured until parsing task (TD-0023)
Open decisions: /health per-dependency timeout (2 s default, TBD); graph extraction approach (ADR-0003); citation visibility (D-0006); Whisper hosted vs local; BM25 index persistence; RRF/fusion parameters; GCP services (Phase 5, D-0032); cache threshold/TTL/vector mechanism (Phase 5, D-0018, D-0032); Qdrant tenant isolation approach (Phase 2 ADR, D-0032); compliance
Next action: start Ingestion/parsing/007. Fix TD-0024 (integration suite red). Owner also: push feat/foundation, add RAG_FRONTEND remote, confirm first CI run (TD-0017); align .env with .env.example.

## Session log (newest first, keep last 5)
### 2026-12-07 (session 11)
Done: Ingestion/compose-budget/001: owner raised core cap to 8 GiB (D-0042); MinIO to core (256m), ClamAV clamav-debian:1.5.5 (1536m), worker 2g; peaks measured (ClamAV 1.07 GiB, MinIO 256 MiB, 0 OOM); TD-0023, L-0012. Evaluator: 0 blocker/major, 3 minors fixed. Committed f1d7d68. Ingestion/deps-and-settings/002: approved deps + D-0043 (own clamd client, en_core_web_lg, CPU torch), ingestion settings, cap 10 GiB (D-0044), Dockerfile uv cache mount (image 7.25 → 4.05 GB). Evaluator: 0 blocker/major, 3 minors fixed.
Committed 1a55dab. Ingestion/schema-migration/003: ingestion models + alembic 0003 (4 tables, no FKs to auth, C-ARCH-1); TD-0024 found (worker integration test 401). Evaluator: 0 blocker/major, 1 minor fixed. Committed 6654e63. Ingestion/object-store/004: S3ObjectStore + fake, tenant key layout, bounded streaming upload (~33 MiB peak at 48/128 MiB, L-0013). Evaluator: 0 blocker/major, 3 minors fixed. Committed 62e1222. Ingestion/upload-api/005: /documents Admin API (upload, versions, dedupe, list/get, streamed download, soft delete, retry), validation, python-multipart + enqueue policy (D-0045), dedupe rule (D-0046); TD-0025, TD-0026, L-0014. Evaluator: 2 majors + 4 minors fixed. Committed 400a3a1. Ingestion/malware-scan/006: own clamd INSTREAM client + scan_version (reject, event, delete), clamd StreamMaxLength 60M, loopback port 3310; TD-0027. Evaluator: 2 majors + 1 minor fixed.
Tests run: make verify exit 0 (unit 288); verify-integration 44 passed, 1 failed pre-existing (TD-0024); alembic check clean; image smoke import ok.
Files modified: docker-compose.yml, scripts/check-compose.py, Makefile, AGENTS.md, .env.example, docs/getting-started.md, backend/tests/unit/{test_compose_budget,test_config}.py, .project/{decisions,LEARNINGS,TECHNICAL_DEBT,progress}.md, specs 001/003

### 2026-12-07 (session 10)
Done: Owner interview for spec 003 Ingestion core (D-0037..D-0040); spec 003 drafted and approved with deps/infra (D-0041); plan.md + tasks.md (Ingestion/001..012) written; G1 passed.
Tests run: make check-trace (0 errors), check-links (0 broken), check-append-only (0 errors). No code changed.
Files modified: .project/decisions.md, .project/specs/003-ingestion-core/{spec,plan,tasks}.md, .project/progress.md

### 2026-12-06/07 (session 9)
Done: Auth/002 committed; Auth/003..010: Argon2id + policy + timing-safe verify; Admin seed on start (advisory lock, TD-0018 resolved); login/refresh rotation with reuse detection/logout//auth/me; route guards in auth.service (require_user/require_admin, must-change gate, Admin-only internal jobs); lockout; Admin user management + own password change (D-0035); Redis fixed-window rate limits (fail open); FR-AUTH-15 security events. Each task reviewed by a fresh-context Evaluator; TD-0019..0022, L-0011 logged.
Tests run: make verify exit 0 (unit 209); integration 19 passed on disposable postgres:18.6 + redis.
Files modified: backend/app/modules/auth/*, app/main.py, app/core/queue.py, tests (unit + integration), .project/{decisions,TECHNICAL_DEBT,LEARNINGS,progress}.md, specs/002-auth/tasks.md

### 2026-12-05/06 (session 8)
Done: Foundation/verify-and-ci/010: make verify runs all FR-FND-09 checks (backend ruff/mypy/pytest/pip-audit, RAG_FRONTEND verify), CI verify + integration jobs, RAG_FRONTEND CI; TD-0017. Spec 001 Implemented (D-0031). Foundation/monitoring-profile/012: profile `monitoring` (Prometheus, Grafana w/ provisioned datasources, Loki, cAdvisor, OTel collector), app logs to Loki by service, spans to collector; live-validated; TD-0016, L-0010, D-0030. Foundation/compose-stack/009: backend + frontend Dockerfiles, api/worker/frontend in Compose (in-network URLs, migrations on api start), `observability` profile (Langfuse 3.227.1, ClickHouse, MinIO), memory limits 4.62 GiB checked by `make check-compose`; live-validated under a separate project; TD-0014, TD-0015, L-0009. Foundation/instrumentation/011: core/telemetry.py (one OTel TracerProvider, OTLP export only with OTEL_EXPORTER_OTLP_ENDPOINT, FastAPI instrumented, /health,/metrics excluded), core/metrics.py (/metrics, request count + latency by route template), JSON logging + `security` logger (event_type=security). TD-0010, TD-0012 resolved; TD-0013 added. D-0029 (owner: /metrics JWT-exempt, internal only). L-0008. Deps from A1 list: opentelemetry-sdk, -instrumentation-fastapi, -exporter-otlp-proto-http, prometheus-client. Evaluator: 0 blockers, 1 major (D-0029), minors fixed.
Tests run: make verify exit 0 (unit 107 passed, audits clean, frontend verify); integration 7 passed on fresh backing services; live core, observability and monitoring stacks validated.
Files modified: backend/app/core/{telemetry,metrics,logging,tracing,config}.py, app/{main,worker}.py, tests/unit/test_instrumentation.py, pyproject.toml, uv.lock, .env.example, docs/getting-started.md, decisions.md, TECHNICAL_DEBT.md, LEARNINGS.md, tasks.md

### 2026-12-04 (session 7)
Done: Foundation/frontend-skeleton/008: Next.js 16 frontend in sibling repo RAG_FRONTEND (D-0028), health page via /api/health route proxy, Vitest 9 tests; D-0027 (companion deps). Foundation/boundary-check/007: scripts/check-boundaries.py in make verify; D-0026 (core must not import modules). Foundation/langfuse-tracing/006: core/tracing.py `@traced` (names only, no I/O captured), Langfuse settings, wired in API + worker; evaluator 0 blocker/major, 4 minors fixed; TD-0012 (Langfuse takes global OTel provider; fix in 011). Tests: 64 unit passed.
Also: Foundation/arq-worker/005: arq added; core/jobs.py ping, core/queue.py (lazy pool, POST /internal/jobs/ping, GET /internal/jobs/{id}, non-prod only), app/worker.py. D-0025 (owner: lazy pool + internal route). Evaluator 2 rounds: 0 blockers; TD-0009..0011.
Tests run: pytest 55 passed; worker integration 1 passed (.env.example); ruff, mypy clean; make verify exit 0. Other integration tests fail: local credential mismatch.
Files modified: backend/app/{worker.py,main.py,core/jobs.py,core/queue.py,core/tracing.py,core/config.py}, .env.example, tests, pyproject.toml, uv.lock, docs/getting-started.md, decisions.md, TECHNICAL_DEBT.md, tasks.md
