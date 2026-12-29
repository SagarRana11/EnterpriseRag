# HLD: 013 Department access

Status: Draft (awaiting owner confirmation)
Diagram: [hld.html](hld.html)
Interview: grilling 2026-12-17, Q1..Q31 (owner accepted all recommendations).

## Concept
One firm per deployment (tenant stays, D-0032). Inside it, documents belong to **departments** (seeded for a finance firm: Retail Banking, Loans & Credit, Payments, HR; more via config or Super Admin). Users hold a role **per department**. Every search runs only over the departments the caller may see, at the classification levels their role allows. A **Super Admin** can search one, several or all departments; every cross-department search is audited. Departments, roles mapping and seed data are config, so the platform stays domain-independent (Q1).

Physical isolation: **one Qdrant collection per department** (Q6). The BM25 sparse vector already lives in the same collection as the dense vector (`chunking/vectorstore.py`), so the keyword index is split per department with no extra work (Q10).

## Roles and visibility (Q4, Q14)
| Role | Scope | Classifications | Manage |
|---|---|---|---|
| Super Admin | all departments + Org-wide + Unassigned | Public, Internal, Confidential | departments, users, memberships, all docs, read all chats (Q7) |
| Dept Admin | own departments + Org-wide | Public, Internal, Confidential (own depts) | users and docs in own depts |
| Contributor | own departments + Org-wide | Public, Internal | upload/tag in own depts |
| Viewer | own departments + Org-wide | Public, Internal | chat only |

Org-wide documents are Public only. Unassigned is Super Admin only (Q17).

## Architecture
- **New module `access`** (Q25): models `Department` (system kinds `org_wide`, `unassigned`), `Membership` (user × department → role), `Classification` enum; `access.service` exposes `resolve_scope(user, requested_departments) -> Scope` (list of department ids + max classification per department), `can_tag(user, departments, classification)`, department CRUD with lifecycle. Memberships are not in the JWT; looked up per request with a cache ≤30 s (Q19). Others import only `access.service` / `access.schemas` (C-ARCH-1).
- **auth**: keeps login/JWT; `Role` gains `super_admin` (old `admin` maps to it, `user` maps to no global role, Q18). Department roles live in `access`.
- **chunking**: `VectorStore` port becomes collection-aware: `ensure_collection(dept_id)`, `upsert(dept_id, …)`, `delete(dept_id, …)`; collection name `chunks_<dept_uuid>` (Q26). Payload gains `classification`. A multi-department document is written to each of its collections (Q9).
- **retrieval**: takes a `Scope` (never from the request body). Searches each department collection in parallel with `classification` filter, merges with RRF (ADR-0008), then rerank + MMR as today. Each hit carries `department_id` for the citation badge (Q12).
- **ingestion**: upload requires `departments` + `classification`; checked by `access.service.can_tag` (Q16). Drive folder connections carry default departments + classification (Q29). Document row stores departments and classification.
- **conversation / agent**: chat request carries optional `departments`; default = all own departments + Org-wide (Q15); Super Admin may choose or pass `all` (Q5). Citations to departments the reader lost show as `restricted` (Q20). Super Admin read-only route over all conversations (Q7).
- **guardrails / telemetry**: audit events (cross-department search, Super Admin chat read, membership change, classification change, department lifecycle) go to the existing security-event table + metrics (Q21).

## Jobs (MD rules)
- `provision_department`: create collection + payload indexes on department create (Q13).
- `retag_document`: on department change, delete chunks from old collections and copy to new ones; classification change is an in-place payload update (Q28).
- `migrate_chunks_to_unassigned`: one-off scroll-and-upsert copy of the `chunks` collection into Unassigned, no re-embedding (Q27). Dropping the old collection needs separate owner approval.
- `purge_department`: deletes the collection and memberships and soft-deletes the department's own documents (D-0130) after double confirmation; archive (soft delete) only hides it from scope (Q13).

## Data flow
1. Upload → access check → document row (departments, classification) → parse → chunk → embed once → upsert to each department collection.
2. Chat → JWT user → `access.resolve_scope` (cache) → retrieval fan-out over scoped collections with classification filter → RRF → rerank → MMR → agent answer with department-badged citations → audit event if cross-department by Super Admin.

## Key decisions and rejected alternatives
- Collection per department over a payload filter in one collection: stronger isolation, chosen by owner. Cost: fan-out latency and collection count. Settles the open D-0032 Qdrant isolation question for departments (new ADR).
- Duplicate chunks per department over a shared collection: keeps "a department reads only its collection" pure.
- Memberships looked up per request over JWT claims: revocation takes effect in ≤30 s, not 15 min.
- Supersedes D-0003 / D-0037 (only Admin uploads/sees documents) and D-0100 (chat over the whole tenant).

## Non-functional
- All-department search (≤10 collections) adds ≤150 ms p95 over a single collection (Q30). Above ~20 departments, revisit (ADR note).
- No retrieval path without a `Scope`; deny by default.

## Risks and open questions
- Agent memory summaries may keep text from departments a user later loses (Q31) → technical debt.
- Phase 2 multi-tenancy multiplies collections (tenants × departments) → ADR must address.
- Frontend (picker, admin screens, badges) is a separate RAG_FRONTEND spec (Q24).
- Qdrant memory per collection under the 10 GiB Compose limit (D-0044): TBD - Requires confirmation by measurement.
