# Plan: Department access (ACC)

## Technical approach
Add an `access` module that owns departments, memberships, classification and scope resolution. Make the chunking vector store collection-aware (one Qdrant collection per department). Retrieval takes a server-built `Scope` and fans out over scoped collections, merging by RRF before rerank and MMR. Ingestion, agent and conversation pass departments and scope through `access.service`. See [hld.md](hld.md).

## Affected modules
- New: `access` (models, repository, service, schemas, api, jobs, cache).
- `auth`: role enum `super_admin`/`user`, migration, `require_super_admin`.
- `chunking`: `VectorStore` port takes `department_id`; collection naming; `classification` payload; write to each department collection.
- `retrieval`: `Scope` parameter, parallel per-collection search, RRF merge, `department_id` on hits.
- `ingestion`: departments + classification on documents, upload and Drive connections; `retag_document` trigger.
- `agent`, `conversation`: departments on chat request, citation `department_id`, `restricted` rendering, Super Admin read routes.
- `guardrails`: new security event kinds (reuse table).
- `core/config.py`: seed file path, cache TTL.

## Architecture changes (ADR links)
- ADR-0009 (new): collection per department; RRF across collections; collection count limit (~20) and Phase 2 tenants × departments note. Settles the department part of the open D-0032 Qdrant isolation question.

## Database changes
- `departments` (id, tenant_id, slug, name, kind: normal|org_wide|unassigned, status: provisioning|active|archived, created_at).
- `memberships` (tenant_id, user_id, department_id, role, unique user+department).
- `document_departments` (document_id, department_id); `documents.classification`.
- Drive connection: default departments + classification.
- Citation JSON gains `department_id`.
- Alembic migration incl. role mapping and seed.

## API / contract changes
- `/admin/departments` CRUD + archive + purge (two-step), `/admin/departments/{id}/members`.
- Upload and Drive connection: `departments`, `classification` required.
- `PATCH /admin/documents/{id}/access` (departments, classification).
- Chat: optional `departments` (list or `all`).
- `/admin/conversations` list/read (Super Admin).
- `/retrieval/search`: optional `departments`.

## Integration points
- `access.service.resolve_scope` called by retrieval API, agent, conversation.
- `access.service.can_tag` called by ingestion.
- Security events via `guardrails.service`.

## Implementation sequence
See [tasks.md](tasks.md): models + ADR → scope service → vector store per collection + migration → retrieval fan-out → ingestion tagging + re-tag → agent/conversation → lifecycle → perf + audit.

## Testing strategy
Unit with fakes for scope rules and tag rules (table-driven over the role/classification matrix). Integration on the owner's `enterpriserag` stack (D-0058): seeded departments, leak tests across collections, migration count check, revocation timing, latency run of 50 queries.

## Risks and trade-offs
- Fan-out latency grows with department count (NFR-ACC-01).
- Duplicate chunks for multi-department documents raise storage.
- Agent memory summaries may keep revoked content (debt).
- Migration touches all live vectors; run with backup and count check; old collection kept until owner approves drop.
