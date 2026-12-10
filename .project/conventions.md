# Conventions

Idiomatic defaults for the approved stack. Rules are in the [constitution](constitution.md); this file covers how.

## Coding
- Python: PEP 8, enforced by ruff (format + lint), full type hints, checked by mypy. Pydantic models for all API and cross-module contracts.
- Layout (D-0005): `backend/app/modules/<module>/` with `api.py` (routes), `service.py` (logic), `schemas.py` (contracts), `repository.py` (data), `adapters/` (external providers). `repository.py` and `adapters/` are added only when a module first owns data or calls a provider. Shared code in `backend/app/core/` (config, auth, logging only).
- Modules communicate only via another module's `service` interface and `schemas` (C-ARCH-1/2).
- Config via environment variables loaded by pydantic-settings; `.env.example` documents every key.
- Async FastAPI handlers; blocking work (parsing, transcription) runs in background workers.
- Frontend: Next.js (App Router) + TypeScript, function components and hooks, ESLint + Prettier.
- Names: `snake_case` Python, `camelCase` TS, `PascalCase` classes/components; files lowercase.

## Testing
- **Seam-first TDD** (D-0071): before writing tests, list the task's seams (`Seams:` in
  `tasks.md`) with what each catches and misses. Then red → green, one test and the least code
  per cycle. Refactor in review, not in the loop.
- **Where tests go:** pure logic → unit tests, table-driven (`parametrize`), in `tests/unit/`.
  Module behaviour → service or HTTP seam against real Postgres/Qdrant/Redis, in
  `tests/integration/`. External ports → one contract suite per port in `tests/contract/`, run
  against the fake (unit) and the real adapter (integration).
- **Mocks:** only external APIs, time and randomness. Never fake our own services, repositories
  or modules. No asserts on call counts or call order of internal code; no private-function
  tests; check results through the seam, not by querying tables.
- **Cases per behaviour:** happy path, permission denied, tenant isolation, failure.
- **Traceability:** tests name the ACs they verify with `@pytest.mark.ac(...)` (several allowed)
  or `ac_xxx_nn` in the name. BDD names (`given_when_then`) for multi-actor workflows.
- **No duplicates:** a behaviour has one test at one seam. A unit test that repeats an
  integration test of the same behaviour is deleted.
- Layout: `backend/tests/unit/`, `integration/`, `contract/`, `eval/` (RAGAS/DeepEval).
- Unit tests never call paid APIs or need containers (FR-FND-09).
- Do not force TDD or BDD onto trivial changes.

## Security
- No secrets in repo; `.env` git-ignored.
- JWT: short-lived access token; signing key from env. Role claim checked server-side on every protected route.
- Validate uploads (type, size) before parsing.
- Log no secrets or full document content; Langfuse traces must respect C-SEC-3.

## Documentation
- Markdown, relative links only (checked by link check).
- One rule, one home; link instead of repeating.
- Unknowns: `TBD - Requires confirmation`. Proposals labelled **Proposed**.
- Spec/task IDs per the spec template; IDs never reused or renumbered (one-time task rename: D-0023).
- Task IDs: `Milestone/task-name/NNN`, kebab-case name, NNN unique within the milestone (D-0023).
- Branches: one per milestone, `feat/<milestone-slug>` (D-0022).
