# Plan: Organizations (ORG)

## Technical approach
- **Isolation first, organizations second.** The database barrier is built and switched on while there is still one organization; sign-up comes after it. A second organization never exists without the barrier.
- **Switch late.** Policies apply only to `rag_app`. Until task 005 changes the connection, the app keeps running as today, so every earlier task can be merged safely.
- **Sessions name their organization.** `core/db.py` offers `org_session(tenant_id)` and `system_session()`. A SQLAlchemy `after_begin` hook sets `app.tenant_id` for each transaction.
- **One link mechanism** for confirmation, invites and password reset: random token, stored hash, purpose, expiry, single use.

## Affected modules
| Module | Change |
|---|---|
| core | `db.py` sessions and start-up check; `email.py` port and SMTP adapter; settings; client address helper |
| auth | organization states, sign-up, confirmation, platform routes, invites, reset, login by email, `active_organizations()`, email and cleanup jobs |
| access | `seed()` split into system departments and the finance seed; provisioning for every organization |
| ingestion | sessions, stale sweep, Drive poll and callback, `tenant_id` on the ingest job |
| chunking, tables, graphrag, evaluation, conversation, guardrails | sessions; sweeps and retention |
| main, worker | build both engines, connect approval to department creation, email queue |

Auth does not import access. Auth defines a port "organization approved"; `main.py` connects it to `AccessService` (MD-4, MD-5).

## Architecture changes (ADR links)
[ADR-0012](../../../docs/adr/0012-row-level-security-per-organization.md), Proposed. `architecture.md` is updated in the last task.

## Database changes
Migrations are additive; the numbers follow 0018.
1. `tenant_id` on `data_table_rows`, `eval_golden_items` and `eval_results`: add, fill from parents, set NOT NULL.
2. Policies and grants for `rag_app` and `rag_system`.
3. `tenants.state`, needed by the sweeps in task 004; the existing organization becomes `active`.
4. `tenants`: contact email, decision fields. `users`: platform flag; unique index on `lower(email)` in place of the per-tenant one. New tables `email_tokens` and `invites`.

Exceptions in the catalog test: `alembic_version` and `eval_sweep_marks`. `tenants` has a policy on its `id`. Roles belong to the server, not the database: `scripts/db-roles.sh` creates them and can be run again; `make infra` and restore call it.

## API / contract changes
- New: the public auth routes, `/platform/organizations`, `/admin/invites`.
- Changed: `/auth/login` and other requests can answer 403 with an organization code; `/auth/me` gains three fields; `/internal/jobs/*` and `/documents/migrate-legacy-chunks` need the platform flag; the admin password reset sends a link and takes no password.
- Removed: `POST /admin/users`. Run `frontend-sync` after the backend commits.

## Integration points
SMTP (Mailpit in development); Redis queue `email`; `scripts/isolated-tests.py`, backup and restore; CI, which needs the roles and Mailpit.

## Implementation sequence
001–005 isolation (B1: 001–003, B2: 004–005), 006–008 organizations and sign-up (B3), 009–011 approval, invites, reset (B4), 012–013 limits and proof (B5).

## Testing strategy
- Unit: state changes as pure transitions (MD-11); email port with a fake and a contract test; anonymous answers for known and unknown emails.
- Integration as `rag_app`, on real Postgres, Redis, Qdrant, Neo4j, MinIO and Mailpit. One shared fixture creates two organizations with documents that differ by one marker word, and the leak tests look for the other marker.
- For each sweep: put work in the second organization and check that it is done. An empty result must fail the test.
- The catalog test guards tables added later.

## Risks and trade-offs
- **Silent empty results** when a session is missed: start-up check, catalog test and sweep tests. Searching for direct `AsyncSession(` use outside `core/db.py` becomes part of `check-boundaries`.
- **Switching the connection** (005) changes `.env` on every machine: the getting-started guide gets the steps, and the old connection can be put back until sign-up is open.
- **Old ingest jobs** without `tenant_id` are in the queue at upgrade: the worker drops them and the stale sweep queues them again.
- **Email uniqueness** could fail on existing data: checked first, nothing changed on failure.
- **Collections grow with departments**: measured in 013; approval limits growth until then.
- **Public opening** still waits for usage limits, hosting and terms. This spec does not open the platform to the internet.
