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
- **TDD** for business logic: define behaviour → failing test → minimum implementation → pass → refactor → full regression.
- **BDD** (Given/When/Then) for complex or multi-actor workflows: write scenarios in the spec; mirror them in test names, e.g. `test_ac_ing_03_given_pdf_when_ingested_then_chunks_indexed`.
- **Contract tests** at every boundary: REST API (OpenAPI schema), module interfaces, provider adapters (mocked responses), Qdrant/Postgres schemas.
- **Traceability**: every test names or tags the AC ID it verifies (`ac_ing_03` in name, or `@pytest.mark.ac("AC-ING-03")`).
- Layout: `backend/tests/unit/`, `backend/tests/integration/`, `backend/tests/contract/`, `backend/tests/eval/` (RAGAS/DeepEval suites).
- Unit tests never call paid external APIs; adapters are faked.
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
