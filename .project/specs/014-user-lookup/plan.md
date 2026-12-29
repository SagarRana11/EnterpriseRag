# Plan: User lookup for membership (ULK)

## Technical approach
Thin route in access; data query in auth behind its service seam (hld.md).

## Affected modules
- auth: `schemas.py` `UserRef`; `repository.py` `search_users` (tenant, active, escaped `ILIKE prefix%`, order, limit); `service.py` `search_users`.
- access: `api.py` route `GET /users/lookup`; `service.py` `can_lookup_users(user)` (Super Admin or Dept Admin of a non-archived department); telemetry event.
- core config: `USER_LOOKUP_RATE_PER_MIN=30`; `.env.example`.

## Architecture changes (ADR links)
None (fits ADR-0009).

## Database changes
None expected. If NFR-ULK-02 misses, add index on `(tenant_id, lower(email))` (migration, flagged in task Evidence).

## API / contract changes
New `GET /users/lookup?q=` → `200 [{id, email}]`, 401/403/422/429. Document in `docs/getting-started.md` API notes.

## Integration points
Frontend spec 009 member picker.

## Implementation sequence
1. auth search (repo + service + schema). 2. access route, permission, rate limit, log; live test.

## Testing strategy
Unit: permission table, `q` validation, escaping, rate-limit 429 and fail-open, log fields. Integration: Postgres query (tenant, inactive, order, limit, literal `%`).

## Risks and trade-offs
Enumeration by Dept Admin: accepted, mitigated (spec Security).
