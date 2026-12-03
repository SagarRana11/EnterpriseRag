# Technical Debt Register

Living register of known engineering compromises, code quality issues, architectural weaknesses and intentionally deferred improvements (D-0020). Defects and product limitations go in `known-issues.md`; debt goes here.

Rules: the agent adds an entry whenever it discovers debt, introduces a temporary workaround, or defers an improvement, and updates it when debt is resolved. Never delete entries; resolved ones move to **Resolved** with date and evidence.

Fields: ID, title, type (code | architecture | test | tooling | docs | security), severity (high | medium | low), introduced (date, task/commit), description, impact, proposed fix, owner/target (task or roadmap step), status (Open | In progress | Resolved).

## Open

### TD-0005 Integration tests need manually started containers
- Type: test    Severity: medium    Introduced: 2026-12-04, FND-003
- Description: `pytest -m integration` expects Postgres/Redis/Qdrant/Neo4j at the URLs in env; nothing starts them yet, and default `pytest` skips them.
- Impact: Live health behaviour is not checked automatically.
- Proposed fix: `make verify-integration` on the Compose stack, run in CI.
- Target: FND-009, FND-010.    Status: Open

### TD-0004 asyncpg has no type information
- Type: tooling    Severity: low    Introduced: 2026-12-04, FND-003
- Description: mypy override `ignore_missing_imports` for `asyncpg` in `backend/pyproject.toml`.
- Impact: asyncpg calls are untyped (only the health check today).
- Proposed fix: Use SQLAlchemy engine from `core/db.py` for the Postgres check once FND-004 lands, or add `asyncpg-stubs` (needs approval).
- Target: FND-004.    Status: Open

### TD-0003 Append-only check only sees changes since its base ref
- Type: tooling    Severity: low    Introduced: 2026-12-03, D-0019 (`scripts/check-append-only.py`)
- Description: Compares against `BASE` (HEAD locally, push/PR base in CI). Edits committed before the check existed, or a base ref chosen too late, are not detected.
- Impact: A tampered decision could slip through if committed without CI.
- Proposed fix: Add a CI job that checks the full history of `decisions.md` once per PR, or a pre-commit hook.
- Target: FND-010 (CI extension).    Status: Open

### TD-0001 Status rule wording vs task markers
- Type: docs    Severity: low    Introduced: 2026-12-03, governance bootstrap
- Description: C-AI-6 says status lives only in `progress.md`, but task markers `[ ] [~] [x]` live in spec `tasks.md` (by design). An evaluator flagged the ambiguity.
- Impact: Agents may misread where task status belongs.
- Proposed fix: New decision clarifying: project/session status in `progress.md`; per-task status in `tasks.md`. (Constitution edit via change workflow.)
- Target: next governance change.    Status: Open

## Resolved

### TD-0002 `httpx` and `httpx2` both declared as dev dependencies
- Type: tooling    Severity: low    Introduced: 2026-12-03, FND-002 / D-0014
- Description: `httpx2` was added for Starlette TestClient; `httpx` may now be redundant.
- Impact: Extra dependency, possible confusion.
- Proposed fix: Remove `httpx` if tests and future HTTP clients do not need it.
- Target: FND-003 (when an HTTP client for health checks is chosen).    Status: Resolved 2026-12-04 (FND-003): `httpx` moved to runtime deps for the Qdrant health check; `httpx2` stays dev-only for TestClient (D-0014). Evidence: `backend/pyproject.toml`.

