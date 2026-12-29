# Spec: User lookup for membership

Feature code: ULK
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-20 (D-0135)
Related ADRs: ADR-0009
HLD: [hld.md](hld.md)

## Objective
Let a Dept Admin find users by email to add them as department members, without exposing the user directory.

## Problem
Membership (`PUT /departments/{id}/members`, spec 013 FR-ACC-03/19) needs a `user_id`. Only Super Admin can list users (`GET /admin/users`). Frontend spec 009 FR-WEBACC-06 needs a user picker for Dept Admins (D-0133).

## Scope
`GET /users/lookup?q=` in the access module; `auth.service.search_users`; rate limit; log event.

## Non-scope
Listing or editing users for Dept Admins; user profile fields beyond email; frontend picker (frontend spec 009).

## Functional requirements
- FR-ULK-01: `GET /users/lookup?q=<prefix>` returns active users of the caller's tenant whose email starts with `q` (case-insensitive), ordered by email, at most 20, as `[{id, email}]`.
- FR-ULK-02: `q` is trimmed; length 2..320, else 422.
- FR-ULK-03: Caller must be Super Admin or Dept Admin of at least one non-archived department, else 403.
- FR-ULK-04: `auth.service.search_users(tenant_id, prefix, limit)` returns `list[UserRef]` (`auth.schemas`); access calls it only through `auth.service`/`auth.schemas`.
- FR-ULK-05: Log event `user_lookup` with caller id and result count; never the query or emails.

## Non-functional requirements
- NFR-ULK-01: Per-user rate limit `USER_LOOKUP_RATE_PER_MIN` (default 30) via the existing Redis `RateLimiter`; over limit → 429 with `Retry-After`; Redis down → fail open like the login limiter.
- NFR-ULK-02: p95 under 100 ms for 10k users in a tenant (prefix query on email; index if needed).
- NFR-ULK-03: Module boundaries hold (`make check-boundaries`).

## Business rules
- BR-ULK-01: Search is tenant-wide, not limited to the caller's departments (a Dept Admin must be able to add someone new).
- BR-ULK-02: Inactive users are never returned.
- BR-ULK-03: `%` and `_` in `q` are literal, not wildcards.

## User scenarios
Given a Dept Admin of Finance, When they search `ali`, Then they get up to 20 active users whose email starts with `ali`, as id + email.
Given a user with only Member roles, When they call the lookup, Then 403.

## Edge cases
No matches → `[]`. `q` with `%`/`_` → matched literally. Users in another tenant never appear. A Dept Admin whose only department is archived → 403.

## Error handling
401 no/invalid token; 403 not allowed; 422 bad `q`; 429 rate limited.

## Security and permissions
Least data: id + email only. Enumeration limited by FR-ULK-02 minimum, max 20, rate limit and log (accepted risk, hld.md). No query text in logs (PII).

## Acceptance criteria
- AC-ULK-01: Super Admin and Dept Admin get matching active users (≤20, id + email only); Member/Viewer get 403.
- AC-ULK-02: Inactive and other-tenant users are excluded; `%`/`_` are literal.
- AC-ULK-03: `q` shorter than 2 → 422.
- AC-ULK-04: 31st call in a minute → 429; Redis down → request served.
- AC-ULK-05: Log has `user_lookup` with count and no query/emails.
- AC-ULK-06: `make check-boundaries` passes; access imports auth only via service/schemas.

## Dependencies
Spec 013 (Implemented, D-0131). Consumer: frontend spec 009 FR-WEBACC-06.

## Open questions
None.
