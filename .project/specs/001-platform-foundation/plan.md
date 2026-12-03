# Plan: Platform Foundation (FND)

## Technical approach
Monorepo: `backend/` (uv project, Python 3.12), `frontend/` (Next.js App Router, TypeScript, Node 22), `docker-compose.yml` at root. Follow layout in [conventions](../../conventions.md).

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
FND-001 → FND-002 → FND-003 → FND-004 → FND-005 → FND-006 → FND-007 → FND-008 → FND-011 → FND-009 → FND-012 → FND-010.

A1 (D-0016): Neo4j added to core stack and health; instrumentation (OTel, Prometheus, JSON/security logs) in `core`; `monitoring` profile. FND-001 and FND-002 remain valid and complete.

## Testing strategy
Unit tests with fakes for all dependencies (`make verify`). Integration tests against Compose services in `make verify-integration` (CI job too). AC IDs in test names.

## Risks and trade-offs
- Self-hosted Langfuse v3 is heavy (ClickHouse, MinIO); isolated in a Compose profile.
- Boundary check is a custom stdlib script (no import-linter dep); simple rules only.
- pip-audit/npm audit can fail on upstream advisories outside our control; failures recorded and accepted via decisions.md if unfixable.
