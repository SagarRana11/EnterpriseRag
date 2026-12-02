# Spec: Platform Foundation

Feature code: FND
Status: Draft
Approved by: -      Approved on: -
Related ADRs: [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md)

## Objective
Runnable, verifiable skeleton of the modular monolith (roadmap step 1) on which every later feature is built. No business features.

## Problem
No code exists. Later features need a module layout, local runtime, migrations, background jobs, tracing and code quality gates first.

## Scope
Backend skeleton, frontend skeleton, Docker Compose stack, config, migrations, worker, tracing wrapper, module boundary check, code checks in `make verify` and CI.

## Non-scope
Auth, ingestion, retrieval, agent, guardrails, evaluation logic, GCP deployment. Calls to OpenAI/Cohere.

## Functional requirements
- FR-FND-01: Backend FastAPI app with one package per ADR-0001 module (auth, ingestion, retrieval, agent, conversation, guardrails, evaluation) plus `core` (config, logging, db, tracing).
- FR-FND-02: `GET /health` returns overall status and per-dependency status for Postgres, Qdrant and Redis.
- FR-FND-03: Configuration loaded from environment via pydantic-settings; `.env.example` documents every key; app fails fast at startup naming any missing required key.
- FR-FND-04: Alembic migrations configured; `alembic upgrade head` succeeds on an empty database.
- FR-FND-05: Arq worker service starts, connects to Redis, and executes a `ping` job enqueued by the API.
- FR-FND-06: Tracing wrapper in `core` sends traces to Langfuse when keys are set and is a no-op when they are absent.
- FR-FND-07: Docker Compose runs api, worker, postgres, qdrant, redis, frontend; self-hosted Langfuse runs under a separate Compose profile `observability`.
- FR-FND-08: React + Vite + TypeScript frontend displays backend health status.
- FR-FND-09: `make verify` runs, in addition to doc checks: ruff format check, ruff lint, mypy, pytest, module boundary check, eslint, prettier check, tsc, vitest, frontend build, pip-audit, npm audit; CI runs the same.

## Non-functional requirements
- NFR-FND-01: No secrets in the repo; `.env` git-ignored.
- NFR-FND-02: No module imports another module's internals; only its `service` and `schemas` (C-ARCH-1/2). Enforced by a script that fails `make verify`.
- NFR-FND-03: `make verify` makes no calls to paid external APIs and needs no running containers for unit tests.
- NFR-FND-04: Core stack (without `observability` profile) starts with `docker compose up` on a laptop with 8 GB RAM. TBD - Requires confirmation of target machine.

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

## Dependencies
New dependencies (approval of this spec approves them): fastapi, uvicorn, pydantic-settings, sqlalchemy, alembic, asyncpg, qdrant-client, arq, redis, langfuse, httpx; dev: ruff, mypy, pytest, pytest-asyncio, pip-audit; frontend: react, vite, typescript, eslint, prettier, vitest, @testing-library/react. Tooling: uv. Docker images: postgres, qdrant, redis, langfuse (+ clickhouse, minio for its v3 stack).

## Open questions
- NFR-FND-04 target machine RAM.
- Integration tests (AC-FND-02/04/05/07) need running containers: run in `make verify-integration` locally and in CI via Compose? Proposed: yes, separate target, also in CI.
