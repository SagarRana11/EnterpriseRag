# HLD: 014 User lookup for membership

Diagram: [hld.html](hld.html)

## Concept
A Dept Admin adding members needs to find users. Today only Super Admin can list users (`GET /admin/users`, auth module). This spec adds a narrow, search-only lookup: type at least 2 characters of an email, get up to 20 active users back as `id` + `email`. Nothing else about a user is exposed. Consumer: frontend spec 009 FR-WEBACC-06 (D-0133).

## Architecture
- **access** (owner of the route): `GET /users/lookup?q=` in `access/api.py`. Checks the caller is Super Admin or Dept Admin of at least one department (`AccessService`), then calls auth through its public seam.
- **auth**: new `auth.service.search_users(tenant_id, prefix, limit)` → `list[UserRef]` (`auth/schemas.py`: `id`, `email`), backed by a repository query: same tenant, `is_active`, `lower(email) LIKE lower(prefix) || '%'`, ordered by email, limited.
- Seams only: access → `auth.service` / `auth.schemas` (C-ARCH-1, `make check-boundaries`). No new tables, no jobs, no sweeps.
- Rate limit: existing Redis `RateLimiter` (auth/ratelimit.py), per user; fails open like today.

## Data flow
Frontend member picker → `GET /users/lookup?q=ali` with JWT → `require_user` → access checks role → rate limit → `auth.service.search_users` → Postgres `users` → `[{id, email}]` → log event `user_lookup` with caller id and result count (no query text, no emails).

## Key decisions and rejected alternatives
- Search-only with prefix ≥ 2 and max 20: Dept Admins cannot dump the user directory. Rejected: opening `GET /admin/users` to Dept Admins (all users, all fields); members-only picker (cannot add new people).
- Route in access calling auth: the permission rule lives in access. Rejected: auth calling access (auth is the lower module).
- Tenant-wide search, not department-limited: a Dept Admin must be able to add someone not yet in any of their departments.

## Risks and open questions
- The rate limit runs after the permission check: denied callers are not rate-limited, but every denial is audited (`access_denied`).
- Email enumeration by a Dept Admin through repeated prefixes: limited by the rate limit and the log event; accepted.
- Rate limit: 30 requests/minute per user (`USER_LOOKUP_RATE_PER_MIN`), owner confirmed (D-0134).
