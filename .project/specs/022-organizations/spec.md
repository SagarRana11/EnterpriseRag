# Spec: Organizations

Feature code: ORG
Status: Draft
Approved by: -      Approved on: -
Related ADRs: [ADR-0012](../../../docs/adr/0012-row-level-security-per-organization.md) (row-level security, Proposed), [ADR-0009](../../../docs/adr/0009-collection-per-department.md) (unchanged)
HLD: [hld.md](hld.md) · Diagram: [hld.html](hld.html) · Decisions: D-0198, D-0199

## Objective
Let many organizations share one hosted platform. Anyone can sign up an organization; the platform Super Admin approves it with one action; after that the organization runs itself, and no organization can see another's data.

## Problem
Data is tenant-ready (D-0032), but the platform serves one tenant: login looks only in the default tenant, accounts are created by an admin with a temporary password, there is no email, several background jobs assume one tenant, and isolation depends on every query carrying its filter.

## Scope
- Organization lifecycle: sign-up, email confirmation, approval, rejection, suspension.
- Platform Super Admin as a flag on an account, with routes for organization requests.
- Email invites; password reset by email.
- One email, one organization.
- Postgres row-level security, and jobs that work for every organization.
- Email port with an SMTP adapter; Mailpit for development.
- Rate limits that work behind the frontend proxy.

## Non-scope
- Usage limits, plans, fair queueing (Phase 2 step 2); hosting and the production email provider (step 3); payments (step 4).
- API keys and the npm package (Phase 3); SSO, SCIM, document-level access.
- Pages for sign-up, approval, invites and password reset: a spec in the frontend repo.
- Choosing departments in an invite: memberships are given after the person joins, as today.
- Deleting an active organization; moving an account between organizations; renaming an organization.

## Functional requirements
Organizations and sign-up
- FR-ORG-01: An organization has one state: `unverified`, `pending`, `active`, `rejected` or `suspended`. Allowed changes: `unverified`→`pending`, `pending`→`active`, `pending`→`rejected`, `rejected`→`active`, `active`→`suspended`, `suspended`→`active`. The default organization is `active`.
- FR-ORG-02: `POST /auth/signup` (organization name, email) needs no login. It stores an `unverified` organization and queues a confirmation email. No account exists yet and no password is asked.
- FR-ORG-03: `POST /auth/verify-email` (token, new password) creates the applicant's account with role `admin`, moves the organization to `pending`, and queues a notice to every platform Super Admin.
- FR-ORG-04: `POST /auth/signup/resend` (email) sends a new link for an `unverified` organization; older links stop working.
- FR-ORG-05: A cleanup job deletes `unverified` organizations after `SIGNUP_EXPIRE_HOURS` (48) and `rejected` ones after `REJECTED_KEEP_DAYS` (30) with their accounts, which frees the email. It never touches an organization that has been active.

Approval
- FR-ORG-06: `GET /platform/organizations` lists organizations with name, applicant email, state and dates, filtered by state. It returns no documents, chats, departments or members.
- FR-ORG-07: `POST /platform/organizations/{id}/approve` moves the organization to `active`, creates its Org-wide and Unassigned departments only, and queues an email to the applicant. No other step is needed. Approving an organization that is already active changes nothing and returns 200; a suspended one gives 409, because only reactivate undoes a suspension.
- FR-ORG-08: `POST /platform/organizations/{id}/reject` (optional reason) moves it to `rejected` and queues an email with the reason. A rejected organization can still be approved until cleanup.
- FR-ORG-09: `POST .../suspend` blocks sign-in, token refresh and every request of its members, and revokes their refresh tokens; data stays. `POST .../reactivate` undoes it. The default organization cannot be suspended.
- FR-ORG-10: The platform Super Admin flag is set at start on the `ADMIN_EMAIL` account of the default organization, also when that account already exists. No route can set or clear it. `GET /auth/me` returns the flag, the organization's name and its state.
- FR-ORG-11: `/platform/*`, `/internal/jobs/*` and `POST /documents/migrate-legacy-chunks` (it works on the whole platform's old collection) require the flag; an Organization Admin gets 403.

Sign-in and people
- FR-ORG-12: Login finds the account by email alone. With the right password but an organization that is not `active`, the answer is 403 with a code: `organization_pending`, `organization_rejected` or `organization_suspended`. A wrong password always gives the generic 401.
- FR-ORG-13: Organization Admins invite by email with a role (`admin` or `user`), list open invites, send one again and cancel one: `/admin/invites`. This replaces `POST /admin/users`, which is removed.
- FR-ORG-14: `POST /auth/accept-invite` (token, new password) creates the account in the inviting organization and returns a token pair. No approval by the Super Admin.
- FR-ORG-15: `POST /auth/forgot-password` (email) queues a reset link; `POST /auth/reset-password` (token, new password) sets the password, clears the lockout and revokes all refresh tokens. `POST /admin/users/{id}/reset-password` no longer takes a temporary password: it queues the same link for a member of the admin's organization.

Email
- FR-ORG-16: Emails are sent by a worker job on its own queue, so parsing never delays them, and are retried on failure. A job carries only the kind and an id; the link's token is made when the email is sent, and only its hash is stored.
- FR-ORG-17: The email port has an SMTP adapter configured by `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_TLS`, `EMAIL_FROM` and `APP_PUBLIC_URL`. Without `SMTP_HOST` the app starts, and sign-up, invites and password reset answer 503.

Isolation and jobs
- FR-ORG-18: The app connects as `rag_app` and the cross-organization path as `rag_system` (ADR-0012); migrations use the owner. The API and worker refuse to start when either connection is a superuser or can bypass row-level security.
- FR-ORG-19: Every table with organization data has `tenant_id` and a row-level policy. `data_table_rows`, `eval_golden_items` and `eval_results` get the column, filled from their parents.
- FR-ORG-20: Sweeps cover all active organizations, taken from auth: chunking, tables, graph and department provisioning. The stale-version sweep, Drive poll, chat retention and online evaluation find work through the system path and process each item in its organization's session. Online evaluation picks turns without their text and reads question and answer in the organization's session. The platform-wide online score gauges read only score values through the system path.
- FR-ORG-21: The ingest job carries `tenant_id`. The Drive callback uses the organization in the saved OAuth state.
- FR-ORG-22: Per-IP limits on public auth routes use the real client address, taken from `X-Forwarded-For` only when the direct peer is in `TRUSTED_PROXIES`.

## Non-functional requirements
- NFR-ORG-01: With all services up, a new organization can be used within 10 s of approval (proposed value).
- NFR-ORG-02: Row-level security adds at most 10% to search p95 on the dev stack (proposed value).
- NFR-ORG-03: Suspension takes effect on the next request; a chat answer already streaming may finish.
- NFR-ORG-04: Tokens and passwords never appear in logs, traces, Redis or error messages; links are stored as hashes only.
- NFR-ORG-05: Qdrant memory per added department collection is measured and recorded, with the number of organizations at which ADR-0009 must be revisited.

## Business rules
- BR-ORG-01: An email belongs to at most one account on the whole platform, compared in lower case.
- BR-ORG-02: The Super Admin approves, rejects, suspends and reactivates. The flag gives no access to another organization's documents, chats, departments or members.
- BR-ORG-03: Accounts are created only by a confirmed sign-up, an accepted invite, or the seeded first admin. Replaces BR-AUTH-01.
- BR-ORG-04: Whoever opens the link chooses the password, so nobody can prepare an account for someone else's email.
- BR-ORG-05: Sign-up, resend and forgot-password always give the same answer, whether or not the email is known. If the email already has an account, a sign-up sends it a note saying so.
- BR-ORG-06: An invite to an email that has an account in another organization looks normal to the inviting admin; the recipient is told that the address is already in use. For the admin's own organization the answer is 409.
- BR-ORG-07: Only the holder of a platform Super Admin account can change it: other admins cannot disable it, change its role or reset its password.
- BR-ORG-08: Links work once. Confirmation lasts 48 h, an invite 7 days, a password reset 1 h.
- BR-ORG-09: Every request needs an `active` organization, except the public auth routes, `/health`, `/metrics` and the Drive callback (D-0057), which checks the organization from its saved state.

## User scenarios
Given a visitor, When they sign up and set a password through the emailed link, Then the Super Admin is notified and signing in says the organization is waiting for approval.
Given a pending organization, When the Super Admin approves it, Then the applicant is emailed and can sign in, create a department and upload without any further setup.
Given an Organization Admin, When they invite a colleague, Then the colleague sets a password from the email and is signed in to the same organization.
Given two organizations with similar documents, When a user of one asks a question, Then no passage, title, table row, graph fact or count of the other appears.
Given an active organization, When it is suspended, Then its members' next request fails and its data is unchanged after reactivation.

## Edge cases
- Several unconfirmed sign-ups with one email: the first confirmed one wins; the others are deleted.
- An invite is accepted while a sign-up with the same email is unconfirmed: the invite wins and the sign-up is deleted.
- Two links for one email used at the same moment: the unique index decides; the loser gets 409.
- Department creation fails at approval: the organization is active, the departments stay `provisioning`, the sweep retries.
- Approve and reject at the same moment: the row is locked; the second gets 409 if the change is not allowed.
- A password reset for an account in a pending or suspended organization works, but does not open access.
- Jobs already queued for a suspended organization finish; sweeps add no new ones.
- The inviting admin is disabled: open invites stay valid until cancelled or expired.

## Error handling
- 400 for an invalid, used or expired link, with one message for all three; 409 for a state change that is not allowed; 429 with `Retry-After` for limits; 503 without email settings.
- SMTP failure: the job retries; after the last try a security event names the kind and id, not the address. The applicant can ask for the link again, and the request list works without the notice.
- Migration: stops before changing anything when two accounts share an email, and lists their ids.

## Security and permissions
- New public routes: signup, signup/resend, verify-email, accept-invite, forgot-password, reset-password. All have a per-IP limit (`PUBLIC_AUTH_RATE_PER_MINUTE`, 10); those that send email also have a limit per address (`EMAIL_PER_ADDRESS_PER_HOUR`, 3).
- Organization names are 2 to 100 characters without control characters or links. The confirmation email does not repeat the name, so sign-up cannot be used to send someone's text to strangers.
- Unknown emails take the same path as known ones; emails are queued, so timing does not reveal accounts.
- Security events: sign-up, confirmation, approval, rejection, suspension, reactivation, invite sent, accepted and cancelled, password reset by link. Ids only.
- Changes to authentication and authorization policy (constitution, Approval boundaries): owner approval of this spec covers them.

## Acceptance criteria
- AC-ORG-01: Sign-up, confirmation, approval, sign-in, creating a department, upload and a chat answer work end to end for a new organization, with only the approval done by the Super Admin (integration, Mailpit).
- AC-ORG-02: Every state change in FR-ORG-01 works through its own route and every other one gives 409, except approving an active organization (FR-ORG-07).
- AC-ORG-03: A new organization has exactly the departments Org-wide and Unassigned.
- AC-ORG-04: Before approval, after rejection and when suspended, sign-in gives the FR-ORG-12 code, and an access token issued earlier is refused; reactivation restores access with the data unchanged.
- AC-ORG-05: An Organization Admin gets 403 on every route in FR-ORG-11; a Super Admin gets 404 for another organization's document, conversation and user.
- AC-ORG-06: The existing `ADMIN_EMAIL` account gets the flag at start and keeps its organization, password and documents; another admin cannot change that account.
- AC-ORG-07: Sign-up, resend and forgot-password answer the same for known and unknown emails.
- AC-ORG-08: A link works once and not after it expires; a resent link disables the older one; no token is found in Redis, logs or the database in readable form.
- AC-ORG-09: Invite, resend, cancel and accept work; `POST /admin/users` is gone; the BR-ORG-06 cases behave as written.
- AC-ORG-10: Password reset by link signs out every session; an admin's reset sends the link and never sets a password.
- AC-ORG-11: Migrations upgrade and downgrade on a database with data; duplicate emails stop the upgrade with nothing changed; child rows get their parent's organization.
- AC-ORG-12: As `rag_app`, a query without a `tenant_id` filter returns only the session's organization, returns nothing without one, and cannot write a row for another; the setting survives a commit and does not stay on a pooled connection.
- AC-ORG-13: The catalog test finds a policy or a listed exception for every table; `rag_system` cannot read document text, messages or table rows; the app refuses to start on a superuser connection.
- AC-ORG-14: With two organizations, search, chat, tables, graph, files, Drive, evaluation, security events and lists show only the caller's own data.
- AC-ORG-15: Each sweep in FR-ORG-20 does its work for a second organization and skips a suspended one; the online score gauges still show values.
- AC-ORG-16: Two clients behind a trusted proxy have separate limits; a forged `X-Forwarded-For` from an untrusted peer is ignored.
- AC-ORG-17: Emails go out while the parse queue is busy; without SMTP settings the three features answer 503 and the rest works.
- AC-ORG-18: Cleanup deletes expired sign-ups and old rejections, frees their emails and leaves every other organization alone.
- AC-ORG-19: NFR-ORG-01, NFR-ORG-02 and NFR-ORG-05 are measured and recorded.
- AC-ORG-20: A backup restores into an empty database with the roles in place, and the app works as `rag_app`.

## Dependencies
- Specs 002, 003, 004, 013, 017, 018, 019 and 020.
- ADR-0012 accepted before implementation.
- New infrastructure: Mailpit container, development only. No new Python package: SMTP uses the standard library.
- Frontend: sign-up, confirmation, waiting, approval, invite and reset pages; the frontend proxy must send `X-Forwarded-For`. Removing `POST /admin/users` and the temporary password on reset breaks the current user page, so both sides ship together.

## Open questions
- Values of NFR-ORG-01 and NFR-ORG-02: proposed by the agent, confirmed with the approval of this spec.
- Production email provider and sender domain: TBD - Requires confirmation (Phase 2 step 3).
- Compliance, terms and data deletion for organizations that leave: TBD - Requires confirmation before the platform is public.
