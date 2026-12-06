# Progress

## Current state
Phase: Phase 1, roadmap step 2 (Auth): spec 002 Implemented (D-0036)
Active spec: none; [002-auth](specs/002-auth/spec.md) Implemented (D-0036)
Active milestone: Auth (branch feat/auth); Foundation done on feat/foundation (not pushed/merged)
Active task: none (Auth/001..010 [x]; all spec 002 tasks done)
Blockers: none
Open decisions: /health per-dependency timeout (2 s default, TBD); graph extraction approach (ADR-0003); citation visibility (D-0006); Whisper hosted vs local; BM25 index persistence; RRF/fusion parameters; GCP services (Phase 5, D-0032); cache threshold/TTL/vector mechanism (Phase 5, D-0018, D-0032); Qdrant tenant isolation approach (Phase 2 ADR, D-0032); compliance
Next action: owner to push/merge feat/auth; then roadmap step 3 spec (owner interview first, D-0021); Auth is the first tenant-ready milestone (`tenant_id` claim + seeded default tenant, D-0032). Owner: push feat/foundation, add RAG_FRONTEND remote, confirm first CI run (TD-0017); align .env with .env.example (profile secrets, ports).

## Session log (newest first, keep last 5)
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

### 2026-12-04 (session 6)
Done: Foundation/alembic-setup/004: core/db.py async engine, Alembic + empty baseline, /health Postgres via SQLAlchemy (TD-0004 resolved), make verify-integration. Evaluator: 0 blocker, 1 major (weak migration test) fixed; TD-0006, TD-0007 logged.
Tests run: pytest 50 passed; integration migration test 1 passed on disposable Postgres; ruff, mypy clean; make verify exit 0
Files modified: backend/app/core/{db,health}.py, backend/alembic*, pyproject.toml, uv.lock, tests, Makefile, TECHNICAL_DEBT.md, tasks.md
Also: D-0024 docker-compose.yml (backing services, validated healthy + 6 integration tests passed via .env.example), docs/getting-started.md, TD-0008 (Qdrant unpinned). Owner must align own .env with new .env.example (POSTGRES_*, ports).

### 2026-12-04 (session 5)
Done: FND-003 `/health` (Postgres, Qdrant, Redis, Neo4j; concurrent, per-check timeout, 503 names failed deps, no error detail exposed). Deps added from approved list: asyncpg, redis, neo4j, httpx (runtime), uvicorn. Evaluator: 0 blocker/major, 5 minor fixed or answered.
Tests run: pytest → 47 passed; pytest -m integration (live containers) → 5 passed; ruff, mypy clean; make verify → exit 0
Files modified: backend/app/core/{health,config}.py, app/main.py, pyproject.toml, uv.lock, tests/unit/test_{health,config}.py, tests/integration/, .env.example, tasks.md, TECHNICAL_DEBT.md (TD-0002 resolved, TD-0004, TD-0005), LEARNINGS.md (L-0006)
Notes: branch feat/fnd-003-health.
