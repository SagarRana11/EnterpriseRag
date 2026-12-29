# Spec: Department access

Feature code: ACC
Status: Implemented (D-0131)
Approved by: sagar rana      Approved on: 2026-12-17
Related ADRs: [ADR-0009](../../../docs/adr/0009-collection-per-department.md) (collection per department, Accepted D-0129)
HLD: [hld.md](hld.md) · Diagram: [hld.html](hld.html) · Interview: D-0126, D-0128

## Objective
Isolate documents and retrieval by department inside one firm, with per-department roles, document classification and a Super Admin who can search one, several or all departments under audit. First seed is a finance firm; departments and roles are config so the platform stays domain-independent.

## Problem
Today RBAC is only `admin`/`user` per tenant (BR-AUTH-02); only Admins upload or see documents (D-0003, D-0037) and every chat user retrieves over the whole tenant (D-0100). A finance firm needs HR, Loans & Credit, Payments and Retail Banking content kept apart, with department staff able to contribute, and central oversight that is explicit and audited.

## Scope
- New `access` module: departments (incl. system `org_wide`, `unassigned`), memberships (user × department → role), classification, scope resolution with a ≤30 s cache.
- Global role Super Admin (the stored auth role `admin`, D-0129); department roles Dept Admin, Contributor, Viewer.
- One Qdrant collection per department (dense + BM25 sparse in the same collection); collection-aware vector store port.
- Ingestion: departments + classification on upload and on Drive folder connections; tag rules.
- Retrieval: scoped fan-out with classification filter, RRF merge, department on each hit.
- Agent/conversation: per-chat department scope, restricted citations, Super Admin read-only chat access.
- Department lifecycle (create provisions, archive, purge), re-tag job, one-off migration to Unassigned.
- Audit events and metrics through existing security events and telemetry.
- Config seed for a finance firm.

## Non-scope
- Frontend (picker, admin screens, badges): separate RAG_FRONTEND spec (D-0126).
- Host-system embedding, external OIDC, pluggable membership sources (Phase 3, D-0125).
- Multiple tenants (Phase 2); custom role builders; per-document user ACLs.
- Purging agent memory summaries after access loss (debt, D-0126).
- Dropping the old `chunks` collection (separate owner approval).

## Functional requirements
- FR-ACC-01: `access.service` is the only entry point for departments, memberships and scope; other modules import only `access.service` / `access.schemas` (C-ARCH-1).
- FR-ACC-02: Departments come from a config seed (finance seed: Retail Banking, Loans & Credit, Payments, HR) plus system departments `org_wide` and `unassigned` with fixed ids; Super Admin can create, rename and archive departments via API.
- FR-ACC-03: A membership links a user to a department with one role: `dept_admin`, `contributor`, `viewer`; a user may hold many memberships.
- FR-ACC-04: The existing `auth` role `admin` is the Super Admin and `user` is a regular user with no memberships until assigned; stored values and the login token are unchanged (D-0129).
- FR-ACC-05: `resolve_scope(user, requested_departments | "all" | None)` returns the departments and the highest classification per department the user may search; `None` means all own departments + `org_wide`; Super Admin may request any set or `all` (incl. `unassigned`); with `None` a Super Admin also gets only own departments + `org_wide`, not audited as cross-department (D-0130).
- FR-ACC-06: Memberships are not in the JWT; scope is looked up per request through a cache whose entries live at most 30 s.
- FR-ACC-07: Each document has one or more departments and one classification (`public`, `internal`, `confidential`).
- FR-ACC-08: Upload and Drive connection create require departments and classification; `can_tag` allows only own departments for contributors and dept admins, any for Super Admin; `confidential` only by dept admin of every tagged department or Super Admin.
- FR-ACC-09: Each department has its own Qdrant collection `chunks_<dept_uuid>` with dense and BM25 sparse vectors and a `classification` payload index; a multi-department document's chunks are written to each of its collections, embedded once.
- FR-ACC-10: Creating a department runs `provision_department` (collection + payload indexes).
- FR-ACC-11: Retrieval requires a `Scope` (never from the request body), searches each scoped collection in parallel with a classification filter, merges by RRF (ADR-0008), then rerank and MMR; each hit carries `department_id`.
- FR-ACC-12: Chat request accepts optional `departments` (list or `all`); agent L1/L2 and guardrails pass the resolved scope to retrieval.
- FR-ACC-13: Citations store `department_id`; when the reader's scope no longer covers that department, the citation is returned as `restricted` with no text or title. Citations stay Admin-only (D-0101, D-0129), so this applies to the Admin citations route.
- FR-ACC-14: Super Admin has read-only routes to list and read any conversation in the tenant.
- FR-ACC-15: Changing a document's departments runs `retag_document` (remove from old collections, copy vectors to new ones); changing classification updates payload in place.
- FR-ACC-16: Archiving a department removes it from every scope; `purge_department` deletes its collection and memberships and soft-deletes its single-department documents (originals kept, BR-ING-04) only after a second confirmation request with a token (D-0130).
- FR-ACC-17: One-off `migrate_chunks_to_unassigned` copies all points of the existing `chunks` collection to the Unassigned collection by scroll and upsert without re-embedding, and marks existing documents `unassigned` / `internal`.
- FR-ACC-18: Audit events go to `security_events` and metrics: cross-department search by Super Admin, Super Admin chat read, membership change, classification change, department create/archive/purge.
- FR-ACC-20: Role permissions are Casbin policies (role, object, action) loaded from config; `access.service` is the only caller of the Casbin enforcer (D-0128).
- FR-ACC-21: `GET /access/me` returns the caller's departments, roles and permission rules in CASL shape (`action`, `subject`, `conditions.department_id`) for the frontend (D-0128).
- FR-ACC-19: Dept Admin can manage memberships and documents only in their departments; Super Admin everywhere. Downloading an original file and deciding a quarantined version need Dept Admin of the document's departments or Super Admin (D-0129).

## Non-functional requirements
- NFR-ACC-01: All-department search over ≤10 collections adds ≤150 ms p95 over a single-collection search (D-0126).
- NFR-ACC-02: Deny by default: no retrieval, document read or chunk write path runs without a scope or tag check.
- NFR-ACC-03: Membership removal takes effect within 30 s.
- NFR-ACC-04: Qdrant memory with seed departments stays inside the core Compose limits (D-0044); measured 2026-12-18 on the dev stack: 536 MiB used of the 1 GiB Qdrant limit with the 6 seed and system department collections (small data; re-measure with production-size data, TBD - Requires confirmation).

## Business rules
- BR-ACC-01: Visibility: Viewer and Contributor see `public` + `internal` in own departments; Dept Admin adds `confidential` in own departments; Super Admin sees all; `org_wide` content is `public` only.
- BR-ACC-02: `unassigned` is visible only to Super Admin.
- BR-ACC-03: A document normally has one department; more only when its content spans them (guidance, not enforced beyond tag rules).
- BR-ACC-04: Every cross-department search by Super Admin is audited, whether chosen departments or `all`.
- BR-ACC-05: Dept Admin cannot read other users' conversations.

## User scenarios
Given an HR viewer, When they ask about salary policy, Then only HR and Org-wide collections are searched and no Payments content appears.
Given a user in Loans and Payments, When they chat without choosing, Then both departments plus Org-wide are searched and each citation shows its department.
Given a Super Admin, When they choose `all`, Then every active department and Unassigned is searched and a security event is written.
Given a user removed from HR, When 30 s have passed, Then HR content no longer appears and old HR citations show `restricted`.

## Edge cases
- User with no memberships: scope is `org_wide` only.
- Requested department outside the user's scope: 403 (not silently dropped).
- Document tagged to an archived department: excluded from search.
- Department collection missing at search: that department is skipped and logged; the rest answer (degraded flag).
- Re-tag while a reindex runs: index, unindex and re-tag of one document never run together (per-document lock); every index run and every re-tag ends by reconciling the stored chunks with the document's current departments and classification.

## Error handling
- 403 for scope or tag violations, with a security event.
- Provisioning failure leaves the department `provisioning`, retried by a sweep; not searchable until `active`.
- Purge without a valid confirmation token: 409.

## Security and permissions
- Scope comes only from the server (JWT user + memberships), never from client-supplied department ids beyond the request filter, which is intersected and checked.
- Collections per department give physical separation; classification filter applied inside each collection.
- Audit per FR-ACC-18; no document text in audit rows.

## Acceptance criteria
- AC-ACC-01: Seeded finance departments and system departments exist after migration; each has an `active` collection.
- AC-ACC-02: A viewer of HR never receives a hit from another department or `confidential` HR content (integration test over seeded data).
- AC-ACC-03: A multi-department document is found from each of its departments and not from others.
- AC-ACC-04: Super Admin `all` search returns hits across departments with `department_id` and writes a security event.
- AC-ACC-05: Contributor cannot tag another department or `confidential` (403 + event).
- AC-ACC-06: Removing a membership stops access within 30 s; citations of a department outside the reader's scope return `restricted`.
- AC-ACC-07: Re-tag moves chunks between collections with no re-embedding; classification change takes effect on next search.
- AC-ACC-08: Migration copies every point from `chunks` to Unassigned (counts match); existing documents searchable by Super Admin only.
- AC-ACC-09: Archive removes a department from all scopes; purge needs a confirmation token.
- AC-ACC-10: All-department search p95 overhead ≤150 ms over 50 queries (NFR-ACC-01).
- AC-ACC-11: Super Admin can read any conversation; Dept Admin gets 403.
- AC-ACC-12: `make check-boundaries` passes with the new module.

## Dependencies
- Specs 002, 003, 004, 005, 008, 009, 012 (Implemented).
- New decisions superseding D-0003, D-0037, D-0100 (logged in D-0126).
- New package: `casbin` (D-0128).

## Open questions
- Qdrant memory per collection (NFR-ACC-04): measure in task Access/perf-audit/008.
