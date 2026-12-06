# Plan: Auth (AUTH)

## Technical approach
All auth code lives in `app/modules/auth` (`api.py`, `service.py`, `schemas.py`, plus internal `models.py`, `repository.py`, `security.py`, `ratelimit.py`). Other modules and `main.py` use only `auth.service` / `auth.schemas` (NFR-AUTH-03). Passwords via `pwdlib` Argon2id; access JWT via `pyjwt` HS256; refresh tokens are random 32-byte opaque strings stored as SHA-256 hashes with a `family_id` for reuse detection.

## Affected modules
`auth` (new logic); `core/config.py` (new settings); `main.py` (router, Admin seed in lifespan, protect `/internal/jobs/*`).

## Architecture changes (ADR links)
None beyond [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md). `core` must not import `auth` (D-0026): the internal jobs router in `core/queue.py` is protected from `main.py` via `include_router(..., dependencies=[Depends(require_admin)])`.

## Database changes
Revision `0002_auth`: `tenants` (id UUID, name, created_at) + seeded default tenant (fixed UUID in settings `DEFAULT_TENANT_ID`); `users` (FR-AUTH-01; unique `(tenant_id, lower(email))`); `refresh_tokens` (id, user_id FK, tenant_id, token_hash unique, family_id, expires_at, revoked_at, created_at). Downgrade drops all three.

## API / contract changes
- `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `POST /auth/password`, `GET /auth/me`.
- Admin: `POST/GET /admin/users`, `GET /admin/users/{id}`, `PATCH /admin/users/{id}` (role, is_active), `POST /admin/users/{id}/reset-password` (resolves spec open question on paths).
- Token response: `{access_token, refresh_token, token_type: "bearer", expires_in}`; refresh token in JSON body (spec open question, revisit with frontend).

## Settings (new, `.env.example`)
`JWT_SECRET` (required, ≥32 bytes), `ACCESS_TOKEN_MINUTES=15`, `REFRESH_TOKEN_DAYS=7`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` (optional), `AUTH_LOCKOUT_THRESHOLD=5`, `AUTH_LOCKOUT_MINUTES=15`, `RATE_LIMIT_PER_MINUTE=20`, `LOGIN_RATE_LIMIT_PER_MINUTE=10`, `DEFAULT_TENANT_ID`.

## Integration points
Postgres (users, tokens); Redis (fixed-window counters `rl:{scope}:{key}:{minute}` with INCR + EXPIRE); `security` logger (FR-FND-13).

## Implementation sequence
Auth/001 → 002 → 003 → 004 → 005 → 006 → 007 → 008 → 009 → 010.

## Testing strategy
Unit tests with fakes (in-memory repository, fake Redis, frozen clock) in `make verify`; migration, seeding, refresh concurrency and Redis limiter in `make verify-integration`. AC IDs in test names. Log-capture tests assert no password/token strings in records (AC-AUTH-12).

## Risks and trade-offs
- Fixed-window limiter allows bursts at window edges; acceptable for < 20 users.
- HS256 shared secret: Phase 5 split may move to RS256 (needs ADR then).
- Concurrent refresh with the same token: row lock (`SELECT ... FOR UPDATE`) so only one wins; loser treated as reuse → whole family revoked. Accepted: client must retry login.
- Lockout enables targeted denial of a known account; mitigated by per-IP login limit.
- Open TD-0006 (engine per /health call): auth uses the shared session factory from `core/db.py`, not per-call engines.

## Open questions
- Refresh token transport (body vs httpOnly cookie): revisit in frontend milestone.
