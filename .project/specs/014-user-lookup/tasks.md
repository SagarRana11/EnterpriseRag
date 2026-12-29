# Tasks: User lookup for membership (ULK)

Task IDs: `Milestone/task-name/NNN` (D-0023). Batches per D-0054. Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked.

- [x] UserLookup/auth-search/001 `auth.service.search_users`, `UserRef`, repository prefix query
  - Covers: FR-ULK-01, FR-ULK-04, BR-ULK-02, BR-ULK-03, NFR-ULK-02, AC-ULK-02
  - Depends on: -
  - Batch: B1
  - Seams (D-0071):
    - Postgres live test: catches tenant/active filter, ordering, limit, literal `%`/`_`; misses route permissions.
  - Output: modules/auth/{schemas,repository,service}.py, alembic 0010 prefix index, tests (unit + integration)
  - Verify: make verify && make verify-integration
  - Evidence: tests/integration/test_user_lookup_live.py (AC-ULK-02, NFR-ULK-02), migration 0010. make verify backend steps pass (unit 753; ruff, mypy, pip-audit, boundaries 0); check-frontend fails only on prettier in 3 pre-existing frontend CSS files; live test_user_lookup_live + test_migrations_live 4 passed; make verify-integration 119 passed, 1 skipped (before 0010). Evaluator round 1 FAIL, round 2 PASS with 2 minors (TD-0054) (2026-12-20).
- [x] UserLookup/route/002 `GET /users/lookup` in access: permission, validation, rate limit, log event, docs
  - Covers: FR-ULK-01, FR-ULK-02, FR-ULK-03, FR-ULK-05, NFR-ULK-01, NFR-ULK-03, BR-ULK-01, AC-ULK-01, AC-ULK-03, AC-ULK-04, AC-ULK-05, AC-ULK-06
  - Depends on: UserLookup/auth-search/001
  - Batch: B1
  - Seams (D-0071):
    - Table-driven unit over role × department state: catches permission gaps; misses real Redis timing.
    - API live test: catches 429 and end-to-end shape; misses frontend use.
  - Output: modules/access/{api,service}.py (log via security_logger), core/config.py, .env.example, docs/getting-started.md, tests
  - Verify: make verify && make verify-integration
  - Evidence: tests/unit/test_user_lookup_api.py (AC-ULK-01, 03, 04, 05), docs/getting-started.md. make verify backend steps pass (unit 753; ruff, mypy, pip-audit, boundaries 0); check-frontend fails only on prettier in 3 pre-existing frontend CSS files; live test_user_lookup_live + test_migrations_live 4 passed; make verify-integration 119 passed, 1 skipped (before 0010). Evaluator round 1 FAIL, round 2 PASS with 2 minors (TD-0054) (2026-12-20).
