BASE ?= HEAD

.PHONY: infra api worker up observability monitoring backup restore obs-down down verify verify-integration check-backend check-frontend check-docs check-trace check-links check-append-only check-boundaries check-compose

ENV_FILE ?= ../.env
INFRA_SERVICES := postgres redis qdrant neo4j minio clamav backup

# --- Local dev: three commands, three terminals (docs/getting-started.md) ---
infra:          ## backing containers (Postgres, Redis, Qdrant, Neo4j, MinIO, ClamAV, daily backup)
	docker compose up -d --wait $(INFRA_SERVICES)

api:            ## migrate, then run the API on the host with reload
	cd backend && uv sync && uv run --env-file $(ENV_FILE) alembic upgrade head
	cd backend && uv run --env-file $(ENV_FILE) uvicorn app.main:app --reload

worker:         ## worker on the host: one process, parse, index and graph queues
	cd backend && uv run --env-file $(ENV_FILE) python -m app.worker

up:             ## everything in Docker (api, worker, frontend + backing services)
	docker compose up -d --build --wait

observability:  ## Langfuse (heavy, opt-in)
	docker compose --profile observability up -d --wait

monitoring:     ## Prometheus, Grafana, Loki, cAdvisor, OTel collector (opt-in)
	docker compose --profile monitoring up -d --wait

backup:         ## one backup now (spec 020)
	docker compose run --rm backup once

restore:        ## replace all data with a backup: make restore STAMP=<name> (asks first)
	./scripts/restore.sh "$(STAMP)"

down:           ## stop all containers, all profiles (data kept)
	docker compose --profile observability --profile monitoring --profile ollama down

FRONTEND_DIR ?= ../frontend

# Single quality gate (FR-FND-09, AC-FND-09). Unit tests need no containers and no paid APIs
# (NFR-FND-03); pip-audit and npm audit query free public advisory databases.
verify: check-docs check-boundaries check-compose check-backend check-frontend

check-backend:
	cd backend && uv run ruff format --check .
	cd backend && uv run ruff check .
	cd backend && uv run mypy app tests
	cd backend && uv run pytest
	cd backend && uv run pip-audit --skip-editable --ignore-vuln CVE-2026-137940  # pillow, no fix yet: TD-0064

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
