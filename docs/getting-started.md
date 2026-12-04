# Getting started

Local setup for EnterpriseRag. Grows as the platform does: each task that adds a service, command or setup step updates this file.

## Prerequisites
- Docker with Compose v2
- [uv](https://docs.astral.sh/uv/) (Python toolchain for `backend/`)
- Python 3 (doc checks in `make verify`)

## 1. Configure environment
```bash
cp .env.example .env
```
Edit `.env`:
- Set `POSTGRES_PASSWORD` and `NEO4J_PASSWORD`. The password in `DATABASE_URL` must equal `POSTGRES_PASSWORD`.
- If a host port is taken (another project's Postgres on 5432, Redis on 6379), change the `*_PORT` value **and** the matching URL.
- Optional: set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` to send traces to Langfuse; leave blank to disable tracing.
- Optional: set `OTEL_EXPORTER_OTLP_ENDPOINT` (e.g. `http://localhost:4318`) to export OpenTelemetry spans; blank keeps them in-process. Logs are JSON on stdout. Prometheus metrics: `GET /metrics` (internal only, D-0029).

The backend reads process env only, never `.env` implicitly; pass it with `uv run --env-file ../.env` (L-0002).

## 2. Start backing services
```bash
docker compose up -d --wait
docker compose ps
```

| Service | Host port (default) | Notes |
|---|---|---|
| Postgres 18 | 5433 | `rag` database |
| Redis 7 | 6380 | Arq queue |
| Qdrant | 6333 | Dashboard: http://localhost:6333/dashboard |
| Neo4j 5 | 7474 (browser), 7687 (bolt) | http://localhost:7474 |

Stop: `docker compose down`. Wipe data too: `docker compose down -v`.

## 3. Backend
```bash
cd backend
uv sync
uv run --env-file ../.env alembic upgrade head
uv run --env-file ../.env uvicorn app.main:app --reload
curl localhost:8000/health
```

Worker (second terminal):
```bash
cd backend
uv run --env-file ../.env arq app.worker.WorkerSettings
```

Frontend lives in the sibling repo `RAG_FRONTEND` (D-0028); clone it next to `RAG_PROJ`. Node 22, third terminal; `/api/health` is proxied to `API_URL` (default `http://localhost:8000`):
```bash
cd ../RAG_FRONTEND
cp .env.example .env   # optional; only API_URL
npm ci
npm run dev        # http://localhost:3000 shows backend health
```

## 4. Checks
```bash
make verify                # doc checks + module boundary check
make verify-integration    # backend integration tests against the Compose services
cd backend && uv run ruff check . && uv run mypy . && uv run pytest
cd ../RAG_FRONTEND && make verify   # frontend checks
```

## Not yet available
Dockerized api, worker and frontend; Langfuse and monitoring profiles: added by spec 001 tasks 009–012.
