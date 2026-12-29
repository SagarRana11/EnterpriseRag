# HLD: Organizations

Status: confirmed by the owner (D-0199), with the changes marked below. Decisions: [D-0198, D-0199](../../decisions.md). Details: [spec](spec.md), [plan](plan.md), [tasks](tasks.md).

Diagram: [hld.html](hld.html)

## Concept
Many organizations share one hosted platform. Someone signs up with an organization name and email, chooses a password from the emailed link, and waits for approval. The platform Super Admin approves with one click; the rest is automatic. The person who signed up is then the Organization Admin: they create departments, upload documents and invite people. No organization can see another's data.

In code an organization is the existing **tenant**: `tenant_id` is already in the login token, most tables, search payloads, graph nodes and file paths.

## Roles
| Role | Stored as | Can do |
|---|---|---|
| Super Admin (platform) | new flag on the user, set for `ADMIN_EMAIL` | List, approve and reject organization requests. The flag gives no access to other organizations' documents or chats. |
| Organization Admin | existing auth role `admin` (called Super Admin in spec 013) | Everything inside their own organization |
| Department Admin, Contributor, Viewer | existing memberships | Unchanged (spec 013) |

The flag keeps the owner's current account working: it stays Organization Admin of the default organization and gains the approval page. Today's `seed_admin` does nothing once any active admin exists, so it must change to set the flag on the existing `ADMIN_EMAIL` account and to look only at the default organization.

## Main flow
1. **Sign up**: organization name and email. Creates the organization (`unverified`). The response is the same whether or not the email is already used.
2. **Verify**: one-time link by email, where the applicant chooses the password and the account is created. *Changed after review:* with the password at sign-up, someone could register another person's email with a password they know. The organization becomes `pending` and the Super Admin gets an email linking to the requests page.
3. **Wait**: signing in with the right password shows "waiting for approval", nothing else.
4. **Approve**: one click. The organization becomes `active`, its Org-wide and Unassigned departments are created, and the applicant is emailed. A failed collection is retried by the existing sweep.
5. **Start**: the admin signs in, creates departments, uploads, and invites people by email. Invited people set their own password and need no approval by the Super Admin.

Organization states: `unverified` → `pending` → `active` or `rejected`; `active` ↔ `suspended`. Expired sign-ups and old rejections are deleted, which frees the email.

## Module changes
| Module | Change |
|---|---|
| auth | Owns organizations, their state, sign-up, verification, approval and invites. Login finds the user by email alone. Every request also checks that the organization is active. |
| access | On approval, creates the system departments only; the finance seed stays for the default organization. `AccessService.seed()` creates both today and must be split. The provisioning sweep covers every active organization. |
| core | Database sessions that carry the current organization; an email port with an SMTP adapter. |
| chunking, tables, graphrag | Sweeps take the list of organizations from auth, not from their own state tables or `DEFAULT_TENANT_ID` (also fixes TD-0077). |
| ingestion | The stale-version sweep and the Drive poll read all organizations at once today; they must find work through the narrow path below. The ingest job carries only a version id and must also carry `tenant_id`. The Drive callback has no login token; it sets the organization from the saved OAuth state. |
| conversation, evaluation | The retention job and the online evaluation sweep also read all organizations at once; same change. The evaluation sweep keeps its single progress mark. |
| retrieval, agent, guardrails | No change in behaviour; they run inside the organization's database session. |

Modules still call each other only through `service` and `schemas` (C-ARCH-1). The composition roots connect approval to department creation (MD-5).

## Isolation
- **Postgres**: existing `tenant_id` filters stay. Row-level security is added as a second barrier, so a query that forgets the filter returns nothing. The app connects with a role that cannot bypass it, and the organization is set at the start of every transaction, because one request may commit more than once.
- **Tables without `tenant_id`**: `data_table_rows`, `eval_golden_items` and `eval_results` get the column, filled from their parent rows.
- **Before the organization is known** (login, refresh, verification, invites) and in sweeps that look for work across organizations, a separate, narrow database path is used. It only finds the work; each item is then processed inside its own organization's session.
- **Qdrant**: keep one collection per department (ADR-0009). Department ids are unique across organizations and every search also filters by `tenant_id`. Approval keeps growth under control. Measure memory per collection, and write a new ADR before it becomes the limit.
- **Neo4j, files, Drive, Redis**: Neo4j nodes, stored files and Drive jobs already carry the tenant; the spec adds two-organization tests for each and checks the Redis keys.

## Changes to existing data
- Email becomes unique across the platform instead of per tenant. The migration stops if it finds duplicates.
- The default organization becomes `active` and keeps its users, departments and documents.

## Alternatives rejected
- **Separate installation per organization**: rejected by the owner (D-0198).
- **Application filters only**: one forgotten filter would show one company's documents to another.
- **A database or schema per organization**: stronger separation, but every migration and connection pool multiplies.
- **Super Admin as a separate account type**: needs a user without an organization, which every table and check assumes today.

## Not in this spec
Usage limits and plans, hosting, payments, API keys, npm package, SSO, document-level access, moving a user between organizations. Sign-up, approval and invite pages get a spec in the frontend repo.

## Risks
- Row-level security touches every database session in the API and the worker; a missed one shows as empty results without an error, which for a sweep means work silently stops. Integration tests must run with the restricted role.
- Public sign-up invites abuse. Limits per IP must work behind the frontend proxy (TD-0030, TD-0022) before the platform is public.
- Emails can fail or land in spam: applicants need a "send again" button, and the requests page must work without the email.
- The platform would hold other companies' documents. Compliance and terms are still `TBD - Requires confirmation`.

## Answered by the owner (D-0199)
1. **Adding people**: email invites replace temporary passwords.
2. **Email sending**: SMTP, with a Mailpit container for development. The production provider is chosen with Hosting.
3. **Suspending**: yes, as the state `suspended`; it blocks sign-in and keeps the data.
4. **Super Admin**: does not read other organizations' documents or chats.
