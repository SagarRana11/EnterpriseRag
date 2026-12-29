# Spec: Auth

Feature code: AUTH
Status: Implemented (D-0036)
Approved by: sagar rana      Approved on: 2026-12-06 (D-0034)
Related ADRs: [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md)

## Objective
Authenticate users and authorise by role (roadmap milestone 2), tenant-ready (D-0032). Interview answers: D-0033.

## Problem
All routes except `/health` and `/metrics` must require a JWT (C-SEC-2, D-0029), but no users, tokens or roles exist yet. `/internal/jobs/*` are unauthenticated (D-0025).

## Scope
`tenants` and `users` tables with a seeded default tenant; first Admin seeded from env; login, refresh, logout; Admin user management; password change and Admin reset; login lockout; per-user rate limiting; JWT dependency used by every protected route; security events.

## Non-scope
Self-registration, email flows (verification, forgot password), SSO/OIDC/SAML, SCIM, API keys, multiple tenants, per-tenant roles (Phase 2). MFA. Frontend login UI (milestone 14, may be built alongside). Document ACLs (Phase 2).

## Functional requirements
- FR-AUTH-01: Migration creates `tenants` and `users` (`id`, `tenant_id`, `email` unique per tenant, `password_hash`, `role` ∈ {admin, user}, `is_active`, `must_change_password`, `failed_logins`, `locked_until`, timestamps) and seeds one default tenant.
- FR-AUTH-02: On api start, if no active Admin exists and `ADMIN_EMAIL` + `ADMIN_PASSWORD` are set, create that Admin in the default tenant; otherwise do nothing. Never overwrite an existing user.
- FR-AUTH-03: `POST /auth/login` (email, password) returns an access JWT (15 min) and a refresh token (7 days).
- FR-AUTH-04: Access JWT (HS256, `JWT_SECRET`) carries `sub` (user id), `tenant_id`, `role`, `exp`, `iat`, `jti`.
- FR-AUTH-05: Refresh tokens are opaque, stored hashed server-side; `POST /auth/refresh` rotates them (old one revoked, new pair issued). Reuse of a revoked refresh token revokes all of that user's refresh tokens.
- FR-AUTH-06: `POST /auth/logout` revokes the given refresh token.
- FR-AUTH-07: A shared dependency validates the access JWT and loads the active user; every route except `/health`, `/metrics`, `/auth/login`, `/auth/refresh` requires it.
- FR-AUTH-08: Admin-only endpoints: create user, list users, get user, disable/enable user, change role, reset password (sets temporary password, `must_change_password=true`).
- FR-AUTH-09: `POST /auth/password` changes own password; requires current password; clears `must_change_password`; revokes the user's other refresh tokens.
- FR-AUTH-10: While `must_change_password` is true, only `/auth/password`, `/auth/logout` and `GET /auth/me` are allowed (403 otherwise).
- FR-AUTH-11: `GET /auth/me` returns own id, email, role, tenant_id, must_change_password.
- FR-AUTH-12: Lockout: 5 consecutive failed logins lock the account for 15 min (`AUTH_LOCKOUT_THRESHOLD`, `AUTH_LOCKOUT_MINUTES`); success resets the counter.
- FR-AUTH-13: Rate limit: 20 req/min per user on authenticated routes (`RATE_LIMIT_PER_MINUTE`), per-IP limit on `/auth/login` (`LOGIN_RATE_LIMIT_PER_MINUTE`, default 10); counters in Redis; exceeded → 429 with `Retry-After`.
- FR-AUTH-14: `/internal/jobs/*` require an Admin JWT; 404 in prod kept (D-0025).
- FR-AUTH-15: Security events logged via the `security` logger: login success/failure, lockout, refresh-token reuse, password change/reset, role change, user disabled, rate limit exceeded, authorisation denied.

## Non-functional requirements
- NFR-AUTH-01: Passwords hashed with Argon2id; plaintext passwords and tokens never logged or returned after creation (except the issued tokens in the login/refresh response).
- NFR-AUTH-02: `JWT_SECRET` required, at least 32 bytes; app fails fast otherwise (FR-FND-03).
- NFR-AUTH-03: Other modules depend on auth only through `auth.service`/`auth.schemas` (C-ARCH-1/2).
- NFR-AUTH-04: Login response time does not reveal whether the email exists (dummy hash on unknown email).
- NFR-AUTH-05: Redis down → rate limiter fails open and logs a security event; auth itself still works.

## Business rules
- BR-AUTH-01: Only Admins create accounts (D-0016); no self-registration.
- BR-AUTH-02: Two roles: admin, user (overview). Phase 1 has one tenant; every user has `tenant_id` (D-0032).
- BR-AUTH-03: An Admin cannot disable or demote themselves, and the last active Admin cannot be disabled or demoted.
- BR-AUTH-04: Password minimum 12 characters, maximum 128.
- BR-AUTH-05: Disabled users cannot log in or refresh; their refresh tokens are revoked on disable.

## User scenarios
Given an Admin seeded from env, When they log in, Then they get access + refresh tokens.
Given an Admin, When they create a user with a temporary password, Then that user must change it on first login before using other routes.
Given a user with 4 failed logins, When the 5th fails, Then the account is locked 15 min and a security event is logged.
Given a user who sent 20 requests in the last minute, When they send another, Then they get 429 with Retry-After.

## Edge cases
Expired access token; tampered token; token of a since-disabled user; refresh token reuse after rotation; email case differences (stored lower-case); concurrent refresh with the same token; seeded Admin env set but Admin already exists.

## Error handling
401 invalid/expired credentials or token (generic message, no detail on which part failed); 403 role or must-change-password; 423 not used: locked accounts get 401 with the same generic message; 409 duplicate email; 422 validation; 429 rate limit.

## Security and permissions
Admin: all user management + `/internal/jobs/*`. User: own `/auth/*` only in this milestone. Later milestones attach their own role rules via the FR-AUTH-07 dependency.

## Acceptance criteria
- AC-AUTH-01: Migration creates tables and default tenant; upgrade + downgrade succeed (integration).
- AC-AUTH-02: Env Admin seeded once; second start creates nothing; existing user unchanged.
- AC-AUTH-03: Valid login returns tokens whose access JWT has the FR-AUTH-04 claims; wrong password returns 401.
- AC-AUTH-04: Refresh rotates; old token rejected; reuse revokes all user refresh tokens.
- AC-AUTH-05: Logout revokes refresh token.
- AC-AUTH-06: Protected route without/expired/tampered token → 401; `/health`, `/metrics` stay open.
- AC-AUTH-07: User calling Admin endpoint → 403; Admin CRUD works; BR-AUTH-03 enforced.
- AC-AUTH-08: Reset → must change password; other routes 403 until changed; change revokes other refresh tokens.
- AC-AUTH-09: Lockout after 5 failures for 15 min; counter resets on success.
- AC-AUTH-10: 21st request in a minute → 429 + Retry-After; login per-IP limit enforced; Redis down → fail open.
- AC-AUTH-11: `/internal/jobs/*` require Admin.
- AC-AUTH-12: Each FR-AUTH-15 event emitted on the security logger; no password or token in any log.
- AC-AUTH-13: Argon2id hashes stored; JWT_SECRET shorter than 32 bytes fails startup.

## Dependencies
New runtime packages (need approval): `pyjwt`, `pwdlib[argon2]`, `email-validator`. Redis (Foundation), Postgres + Alembic (Foundation).

## Open questions
- Exact Admin endpoints paths (`/admin/users...` proposed). TBD - Requires confirmation in plan.
- Refresh token transport for the browser (JSON body vs httpOnly cookie): decide with frontend milestone; body for now. TBD - Requires confirmation.
