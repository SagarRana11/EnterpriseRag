BASE ?= HEAD

.PHONY: verify verify-integration check-backend check-frontend check-docs check-trace check-links check-append-only check-boundaries check-compose

ENV_FILE ?= ../.env
FRONTEND_DIR ?= ../RAG_FRONTEND

# Single quality gate (FR-FND-09, AC-FND-09). Unit tests need no containers and no paid APIs
# (NFR-FND-03); pip-audit and npm audit query free public advisory databases.
verify: check-docs check-boundaries check-compose check-backend check-frontend

check-backend:
	cd backend && uv run ruff format --check .
	cd backend && uv run ruff check .
	cd backend && uv run mypy app tests
	cd backend && uv run pytest
	cd backend && uv run pip-audit --skip-editable

# Frontend lives in its own repo (D-0028): eslint, tsc, prettier, vitest, build, npm audit.
# Skipped when FRONTEND_DIR is absent (e.g. backend-only CI); that repo's CI runs it too.
check-frontend:
	@if [ -d "$(FRONTEND_DIR)" ]; then $(MAKE) -C "$(FRONTEND_DIR)" verify; \
	else echo "check-frontend: $(FRONTEND_DIR) not found, skipped"; fi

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

# AC-FND-15: core Compose memory limits <= 10 GiB, D-0044 (needs the docker CLI, not a daemon).
check-compose:
	python3 scripts/check-compose.py

# Needs Postgres, Qdrant, Redis, Neo4j running and a filled-in .env (L-0002).
# CI: make verify-integration ENV_FILE=../.env.example (path relative to backend/).
verify-integration:
	cd backend && uv run --env-file $(ENV_FILE) pytest -m integration
