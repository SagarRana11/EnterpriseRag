# Plan: Platform Foundation (FND)

## Technical approach
Repos: `RAG_PROJ` holds `backend/` (uv project, Python 3.12) and `docker-compose.yml` at root; the frontend (Next.js App Router, TypeScript, Node 22) is the sibling repo `RAG_FRONTEND` (D-0028). Follow layout in [conventions](../../conventions.md).

## Affected modules
All module packages created empty except `core`.

## Architecture changes (ADR links)
None beyond [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md).

## Database changes
Alembic env with async engine; one empty baseline revision. Per-module tables arrive in later specs.

## API / contract changes
`GET /health` → `{status, dependencies: {postgres, qdrant, redis}}`.

## Integration points
Postgres, Qdrant, Redis, Neo4j; Langfuse (`observability` profile); Prometheus, Grafana, Loki, cAdvisor, OTel collector (`monitoring` profile).

## Implementation sequence
Foundation/001 → 002 → 003 → 004 → 005 → 006 → 007 → 008 → 011 → 009 → 012 → 010.

A1 (D-0016): Neo4j added to core stack and health; instrumentation (OTel, Prometheus, JSON/security logs) in `core`; `monitoring` profile. Foundation/001 and Foundation/002 remain valid and complete.

## Testing strategy
Unit tests with fakes for all dependencies (`make verify`). Integration tests against Compose services in `make verify-integration` (CI job too). AC IDs in test names.

## Risks and trade-offs
- Self-hosted Langfuse v3 is heavy (ClickHouse, MinIO); isolated in a Compose profile.
- Boundary check is a custom stdlib script (no import-linter dep); simple rules only.
- pip-audit/npm audit can fail on upstream advisories outside our control; failures recorded and accepted via decisions.md if unfixable.
