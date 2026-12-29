# Spec: Platform Foundation

Feature code: FND
Status: Implemented (D-0031)
Approved by: sagar rana      Approved on: 2026-12-03 (D-0013); A1 approved 2026-12-03 (D-0017)
Amendments: A1 (2026-12-03, scope discovery D-0016)
Related ADRs: [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md), [ADR-0003](../../../docs/adr/0003-graphrag-neo4j.md), [ADR-0004](../../../docs/adr/0004-observability-stack.md)

## Objective
Runnable, verifiable skeleton of the modular monolith (roadmap step 1) on which every later feature is built. No business features.

## Problem
No code exists. Later features need a module layout, local runtime, migrations, background jobs, tracing and code quality gates first.

## Scope
Backend skeleton, frontend skeleton, Docker Compose stack, config, migrations, worker, tracing wrapper, module boundary check, code checks in `make verify` and CI.

## Non-scope
Auth, ingestion, retrieval, agent, guardrails, evaluation logic, GCP deployment (Phase 2). Calls to OpenAI/Cohere. Grafana dashboards beyond datasource provisioning. Sentry (dropped, D-0016).

## Functional requirements
- FR-FND-01: Backend FastAPI app with one package per ADR-0001 module (auth, ingestion, retrieval, agent, conversation, guardrails, evaluation) plus `core` (config, logging, db, tracing).
- FR-FND-02: `GET /health` returns overall status and per-dependency status for Postgres, Qdrant and Redis.
- FR-FND-03: Configuration loaded from environment via pydantic-settings; `.env.example` documents every key; app fails fast at startup naming any missing required key.
- FR-FND-04: Alembic migrations configured; `alembic upgrade head` succeeds on an empty database.
- FR-FND-05: Arq worker service starts, connects to Redis, and executes a `ping` job enqueued by the API.
- FR-FND-06: Tracing wrapper in `core` sends traces to Langfuse when keys are set and is a no-op when they are absent.
- FR-FND-07: Docker Compose runs api, worker, postgres, qdrant, redis, frontend; self-hosted Langfuse runs under a separate Compose profile `observability`.
- FR-FND-08: Next.js (React, TypeScript) frontend displays backend health status.
- FR-FND-09: `make verify` runs, in addition to doc checks: ruff format check, ruff lint, mypy, pytest, module boundary check, eslint, prettier check, tsc, vitest, frontend build, pip-audit, npm audit; CI runs the same. Container-backed integration tests run in a separate `make verify-integration` target, which CI runs only when started by hand (D-0013, D-0213).

- FR-FND-10 (A1): `GET /health` also reports Neo4j status.
- FR-FND-11 (A1): Docker Compose core stack also runs Neo4j.
- FR-FND-12 (A1): Compose profile `monitoring` runs Prometheus, Grafana (provisioned datasources), Loki, cAdvisor and an OpenTelemetry collector.
- FR-FND-13 (A1): `core` instrumentation: OpenTelemetry tracing of HTTP requests, Prometheus `/metrics` endpoint, structured JSON logs with a distinct security-event logger; all no-op or local-only when backends are absent.

## Non-functional requirements
- NFR-FND-01: No secrets in the repo; `.env` git-ignored.
- NFR-FND-02: No module imports another module's internals; only its `service` and `schemas` (C-ARCH-1/2). Enforced by a script that fails `make verify`.
- NFR-FND-03: `make verify` makes no calls to paid external APIs and needs no running containers for unit tests.
- NFR-FND-04: Core stack (without `observability` profile) starts with `docker compose up` on a laptop with 8 GB RAM (D-0013).

- NFR-FND-05 (A1): Core stack incl. Neo4j stays within the 8 GB target; `observability` and `monitoring` profiles are opt-in.

## Business rules
None (foundation only).

## User scenarios
Given a fresh clone and a filled `.env`, When the developer runs `docker compose up`, Then all core services become healthy and the frontend shows "healthy".

## Edge cases
- Dependency down: `/health` reports it as down and returns HTTP 503.
- Langfuse keys missing: app runs; tracing disabled with one startup log line.

## Error handling
Startup config errors exit non-zero with the missing key names. Health checks time out per dependency (timeout value TBD; proposed 2 s).

## Security and permissions
`/health` is public and exposes no versions or secrets. Other endpoints arrive with auth (spec 002).

## Acceptance criteria
- AC-FND-01: Each ADR-0001 module package exists with `api.py`, `service.py`, `schemas.py`; app imports cleanly.
- AC-FND-02: `/health` returns 200 with all dependencies up, 503 naming the failed dependency when one is down.
- AC-FND-03: Starting with a required key missing exits non-zero and names the key; `.env.example` lists every settings field.
- AC-FND-04: `alembic upgrade head` then `alembic downgrade base` succeed against Postgres.
- AC-FND-05: A `ping` job enqueued by the API is executed by the worker and its result read back.
- AC-FND-06: With Langfuse keys unset, traced functions run unchanged; with keys set, a trace is emitted (verified with a fake client).
- AC-FND-07: `docker compose up` brings all core services to healthy; `--profile observability` adds Langfuse and its UI responds.
- AC-FND-08: Frontend renders backend health status (Vitest with mocked fetch).
- AC-FND-09: `make verify` runs all checks listed in FR-FND-09 and exits non-zero if any fails; CI runs `make verify`.
- AC-FND-10: A deliberate cross-module internal import makes the boundary check fail.
- AC-FND-11: `.env` is git-ignored and no secret-looking value is committed.

- AC-FND-12 (A1): With Neo4j down, `/health` returns 503 naming neo4j; up, it reports ok.
- AC-FND-13 (A1): `docker compose --profile monitoring up` brings Prometheus, Grafana, Loki, cAdvisor and the OTel collector to healthy; Prometheus scrapes the API's `/metrics`.
- AC-FND-14 (A1): `/metrics` exposes request count and latency; a request produces an OTel span (verified with an in-memory exporter); log lines are valid JSON and security events carry `event_type=security`.
- AC-FND-15 (A1): `docker compose up` core stack incl. Neo4j has memory limits summing to ≤ 6 GB (raised to ≤ 8 GiB by D-0042, ≤ 10 GiB by D-0044).

## Dependencies
New dependencies (approval of this spec approves them): fastapi, uvicorn, pydantic-settings, sqlalchemy, alembic, asyncpg, qdrant-client, arq, redis, langfuse, httpx; dev: ruff, mypy, pytest, pytest-asyncio, pip-audit; frontend: next, react, typescript, eslint, prettier, vitest, @testing-library/react. Tooling: uv. Docker images: postgres, qdrant, redis, langfuse (+ clickhouse, minio for its v3 stack).
A1 additions: neo4j (Python driver), opentelemetry-sdk + FastAPI instrumentation + OTLP exporter, prometheus-client; images: neo4j, prometheus, grafana, loki, cadvisor, otel-collector.

## Open questions
None (resolved in D-0013).
