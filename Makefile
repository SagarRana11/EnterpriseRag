BASE ?= HEAD

.PHONY: verify verify-integration check-docs check-trace check-links check-append-only check-boundaries

# Single quality gate. Code checks (ruff, mypy, pytest, eslint, vitest, build, audit)
# are added here once the stack is scaffolded.
verify: check-docs check-boundaries

check-docs: check-trace check-links check-append-only

check-trace:
	python3 scripts/check-trace.py .project/specs

check-links:
	python3 scripts/check-links.py .

check-append-only:
	python3 scripts/check-append-only.py $(BASE)

# NFR-FND-02: modules import each other only via service and schemas.
check-boundaries:
	python3 scripts/check-boundaries.py backend/app

# Needs Postgres, Qdrant, Redis, Neo4j running and a filled-in .env (L-0002).
verify-integration:
	cd backend && uv run --env-file ../.env pytest -m integration
