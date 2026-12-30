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
- Set `POSTGRES_PASSWORD` (URL-safe characters only) and `NEO4J_PASSWORD`. The password in `DATABASE_URL` must equal `POSTGRES_PASSWORD`.
- Set the profile secrets (`LANGFUSE_SALT`, `LANGFUSE_ENCRYPTION_KEY`, `LANGFUSE_NEXTAUTH_SECRET`, `CLICKHOUSE_PASSWORD`, `GRAFANA_ADMIN_PASSWORD`) and `MINIO_ROOT_PASSWORD` (core MinIO); Compose requires them even with the profiles off. Generate with `openssl rand -hex 32`.
- Set `JWT_SECRET` (required, at least 32 bytes; `openssl rand -hex 32`). The api and `docker compose` refuse to start without it; an existing `.env` must add it.
- Optional: set both `ADMIN_EMAIL` and `ADMIN_PASSWORD` (one alone is rejected) to create the first Admin on api start (only when no Admin exists). Other auth settings have working defaults; see the Auth block in `.env.example`.
- If a host port is taken (another project's Postgres on 5432, Redis on 6379), change the `*_PORT` value **and** the matching URL.
- Optional: set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` to send traces to Langfuse; leave blank to disable tracing. Dev only: `LANGFUSE_TRACE_CONTENT=true` puts document content (Docling layout/OCR, picture crops, vision output, raw and redacted text, chunks, embedding heads) into the ingest and index traces, grouped by session = document id (D-0094); never in prod.
- Optional: set `OTEL_EXPORTER_OTLP_ENDPOINT` (e.g. `http://localhost:4318`) to export OpenTelemetry spans; blank keeps them in-process. Logs are JSON on stdout. Prometheus metrics: `GET /metrics` (internal only, D-0029).

- Ingestion (spec 003): `S3_*` point at MinIO (`S3_SECRET_KEY` = `MINIO_ROOT_PASSWORD` locally), `CLAMAV_HOST`/`CLAMAV_PORT` at clamd. Google Drive stays off while `GDRIVE_CLIENT_ID`/`_SECRET`/`_REDIRECT_URI` are blank; when set, `GDRIVE_TOKEN_KEY` (Fernet key) is required. `GDRIVE_REDIRECT_URI` must be `<api>/connectors/gdrive/callback` and registered in the Google OAuth client; after consent the browser goes to `GDRIVE_CONNECTED_REDIRECT_URL?gdrive=connected|error` (D-0056). Connect via `GET /connectors/gdrive/auth-url` (Admin), add folders, then `POST /connectors/gdrive/sync` or wait for the poll (`GDRIVE_POLL_MINUTES`). Integration tests run on this same stack and wipe its Postgres (`alembic downgrade base`); run `alembic upgrade head` afterwards, then restart the API (or call `auth.service.seed_admin`) so the env Admin is seeded again; otherwise sign-in fails with "Invalid email or password" (D-0058). The end-to-end ingestion check (every supported format → `ready` → read back through `ingestion.service.get_active_parsed`) is `uv run --env-file ../.env pytest -m integration tests/integration/test_ingestion_e2e_live.py` from `backend/`.
- User lookup (spec 014, for the member picker): `GET /users/lookup?q=<email prefix>` (Super Admin or any Dept Admin; others 403). `q` is trimmed and must be 2..320 characters (else 422); returns at most 20 active users of the tenant as `[{id, email}]`. Limited per user to `USER_LOOKUP_RATE_PER_MIN` (default 30) calls a minute, then 429 with `Retry-After`; fails open if Redis is down. Migration `0010` adds the prefix index.
- Documents API (Admin only): `POST /documents` (multipart `file`, optional `title`), `POST /documents/{id}/versions`, `GET /documents`, `GET /documents/{id}`, `GET /documents/{id}/versions/{vid}/original`, `DELETE /documents/{id}`, `POST /documents/{id}/versions/{vid}/retry`. Allowed: PDF, DOCX, PPTX, XLSX, CSV, HTML, MD, TXT up to `INGEST_MAX_BYTES`.
- Chunking and indexing (spec 004): dense embeddings default to local Qwen3-Embedding-0.6B (`EMBED_PROVIDER=local`, D-0075). On a Mac run the native Ollama app and `ollama pull qwen3-embedding:0.6b` once; a host-run worker uses `EMBED_BASE_URL=http://localhost:11434/v1`, containers use `host.docker.internal`. Without native Ollama: `docker compose --profile ollama up -d ollama` (CPU, host port 11435) and set `EMBED_BASE_URL_DOCKER=http://ollama:11434/v1`. For OpenAI set `EMBED_PROVIDER=openai`, `OPENAI_API_KEY`, `EMBED_MODEL=text-embedding-3-small`, `EMBED_DIM=1536` and a new `QDRANT_COLLECTION`, then re-index (the worker refuses a collection of another dimension). Chunk size and batching: `CHUNK_TOKENS`, `CHUNK_OVERLAP`, `EMBED_BATCH` (use about 16 with a local model: each batch must finish in 60 s; a failed batch is retried alone, FR-CHK-17); sections under `CHUNK_MIN_SECTION_TOKENS` (default 100) merge into the next section of the same parent (FR-CHK-13); chunks go to the Qdrant collection `QDRANT_COLLECTION` (Qdrant pinned to v1.20.3). The image bakes the tiktoken `cl100k_base` and FastEmbed `Qdrant/bm25` models (no runtime download); a host-run worker downloads them once on first use. Indexing runs in the worker: a document is indexed when a version becomes active, unindexed when deleted, and a sweep every `INDEX_SWEEP_MINUTES` catches missed events. `GET /documents/{id}` shows `index_status`, `indexed_version`, `chunk_count`; `POST /documents/{id}/reindex` (Admin) re-runs indexing (202; 409 without an active version; 503 if Redis is down, the sweep retries). End-to-end check through the API (jobs pass through Redis and run in-process; fake embeddings, real Qdrant and bm25): `uv run --env-file ../.env pytest -m integration tests/integration/test_chunking_e2e_live.py` from `backend/`; it uses its own Arq queue, so a running dev worker is fine (L-0020). The embedder contract (`tests/unit/test_core_ai_embedder_contract.py`) runs the real adapter for `EMBED_PROVIDER` under `-m integration`: `local` needs Ollama with the model pulled; `openai` runs only when `OPENAI_API_KEY` is set (paid calls).
- Picture description (spec 006, D-0087): pictures in PDF, DOCX and PPTX are described by Qwen2.5-VL on Ollama at ingestion. Run `ollama pull qwen2.5vl:7b` once (~6 GB). Host-run worker: `VISION_BASE_URL=http://localhost:11434/v1`; containers use `VISION_BASE_URL_DOCKER` (default `host.docker.internal`). `VISION_ENABLED=false` turns it off; `VISION_MAX_PICTURES`, `VISION_TIMEOUT_S`, `VISION_MIN_AREA` bound the work (a picture under the area floor is still kept when it spans `VISION_MIN_WIDTH`, default 0.4, of the page width, D-0092). `VISION_CONTEXT_WORDS` (default 80) words of text before and after each figure go to the model as context; a heading directly above a figure becomes its caption (D-0090). A failed or slow description never fails the document: the upload report's `picture_description` check shows "N of M pictures described". Apply migration 0006 (`uv run alembic upgrade head`). Measured: about 70 s per picture on the first call, which includes loading the model. `VISION_MAX_TOKENS` (default 512) caps each answer and `VISION_CONCURRENCY` (default 2) pictures are described at once (D-0095); for real parallelism start Ollama with `OLLAMA_NUM_PARALLEL=2` (Ollama app: `launchctl setenv OLLAMA_NUM_PARALLEL 2`, then restart it). When Ollama handles one request at a time (its default), set `VISION_CONCURRENCY=1`: a second picture would wait in the queue while its `VISION_TIMEOUT_S` runs. Pictures over `VISION_MAX_PIXELS` (default 1200000) are shrunk so they fit the model's context. For a picture that was not described, the worker log line `ingestion_figure_skipped` names the page and the reason (`timeout`, `too_large`, `connection`, `http_<status>`, `empty_answer`) (D-0200). Mermaid is kept only when it has directed edges.
- Retrieval (spec 005): `POST /retrieval/search {query, document_ids?, source?, departments?}` (Super Admin; Dept Admin for the departments they administer, D-0194) returns cited hits: dense + BM25 in one Qdrant RRF query (`RETRIEVAL_PREFETCH`, `RETRIEVAL_CANDIDATES`), Cohere `rerank-v3.5` (`COHERE_API_KEY`, called over httpx; without a key the result says `degraded: ["rerank"]`), MMR (`RETRIEVAL_FINAL_K`, `RETRIEVAL_MMR_LAMBDA`). The query is PII-redacted (Presidio, loaded in the API at startup) before it goes to Cohere. The dashboard "Retrieval" (Grafana, folder EnterpriseRag, profile `monitoring`) shows search p50/p95/p99 against the 1 s target, per-stage p95, degraded rate and errors; metrics come from `/metrics` (`retrieval_*`); Prometheus scrapes both `api` (Compose) and `api-host` (`host.docker.internal:8000`, API run on the host), so the one not in use shows as down. The reranker contract runs against real Cohere under `-m integration` only when `COHERE_API_KEY` is set (paid calls).
- Agent and conversation (spec 008): `ollama pull qwen2.5:7b-instruct` (default `LLM_PROVIDER=local`, `LLM_BASE_URL`, `LLM_MODEL`; `LLM_PROVIDER=openai` needs `OPENAI_API_KEY`, `LLM_PROVIDER=anthropic` needs `ANTHROPIC_API_KEY` (`LLM_ANTHROPIC_MODEL`, `LLM_ANTHROPIC_FAST_MODEL`, `LLM_ANTHROPIC_EFFORT`, D-0168); both PII-redact every prompt first). Restart the API and worker after a switch. Embeddings, vision and the evaluation judge stay on Ollama. Optional `LLM_FAST_MODEL` / `LLM_OPENAI_FAST_MODEL` (same provider, e.g. `ollama pull qwen2.5:3b-instruct`) runs the agent's control calls (classify/rewrite, plan, enhance, evaluate, reformulate) on a faster model; unset = main model. Any signed-in user: `POST /conversations` → `{id}`; `POST /conversations/{id}/messages {content}` streams Server-Sent Events `step` (classifying, searching, answering; the follow-up rewrite now rides on the classify call, D-0109), `token`, `error`, `done {message_id}`; `GET /conversations/{id}/messages` returns the history. Users never see citations (D-0101): Admin reads them with `GET /admin/conversations/{id}/messages/{message_id}/citations`, and with `LANGFUSE_TRACE_CONTENT=true` (dev) each turn's Langfuse trace (session = conversation id) carries the answer and cited documents. Memory: last `MEMORY_RECENT_TURNS` turns + a rolling summary (`MEMORY_SUMMARY_TOKENS`), refreshed in the background after each turn (D-0110). L2 evidence check: rerank score per sub-question against `AGENT_JUDGE_MIN_SCORE` (default 0.3, D-0111); the LLM judge runs only when the reranker is down. Passages with a rerank score below `AGENT_MIN_CHUNK_SCORE` (default 0.4, D-0167; 0 = off) are not sent to the answer LLM, except the best ones needed to reach `AGENT_MIN_CHUNKS` (default 5, D-0190). Dashboard "Agent" shows first-token and turn latency p50/p95/p99 against the 3 s / 15 s L1 targets, turns by intent and outcome, plus turn p95 and turn rate by level (`l1`/`l2`; L2 soft budget 30 s) and the L2 retry-loop distribution (`agent_l2_retry_loops`); all `agent_*` series carry a `level` label (spec 009). Try: `curl -N -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"content":"What is the leave policy?"}' localhost:8000/conversations/$ID/messages`.
- Guardrails (spec 012, D-0113, D-0116): the API loads two local ONNX classifiers at startup and will not start without them: ProtectAI `deberta-v3-base-prompt-injection-v2` (injection) and `unbiased-toxic-roberta-onnx` (toxicity), ~700 MB. The image bakes them; a host-run API downloads them to the Hugging Face cache on first start (leave `HF_HUB_OFFLINE` unset that time). Settings: `GUARDRAIL_INJECTION_THRESHOLD`, `GUARDRAIL_TOXICITY_THRESHOLD`, `GUARDRAIL_TIMEOUT_S`. Blocks and dropped chunks are listed by `GET /admin/security-events` (Admin; `rail`, `user_id`, `since`, `until`, `cursor`, `limit`). The classifier sample test runs under `-m integration` (`tests/integration/test_core_guardrails_classifiers_live.py`).
- Guardrails topic rail (FR-GRD-04, D-0120): a NeMo Colang denylist in `backend/app/modules/guardrails/rails/` (weapons, self-harm, malware, illegal drugs), matched by the FastEmbed `all-MiniLM-L6-v2` embedding model, with no LLM call. The image bakes the model; a host-run API downloads it on first start. To add a topic, add a `define user ask ...` block, a `BLOCK:<topic>` bot message and a flow to `topics.co`. Settings: `GUARDRAIL_TOPIC_ENABLED`, `GUARDRAIL_TOPIC_THRESHOLD`, `GUARDRAIL_NEMO_SELF_CHECK` (adds one LLM call per chat message; off by default, D-0123: a local LLM exceeds the 2 s rail timeout). Live test: `tests/integration/test_core_guardrails_nemo_live.py`.
- Guardrails cooldown and ingestion (FR-GRD-12, FR-GRD-13, D-0121): 3 input-rail blocks by one user within 10 minutes pause that user's chat messages for 10 minutes (`POST /conversations/{id}/messages` returns 429 with `Retry-After`; other routes keep working). Settings: `GUARDRAIL_COOLDOWN_BLOCKS`, `GUARDRAIL_COOLDOWN_WINDOW_S`, `GUARDRAIL_COOLDOWN_S`. The ingestion worker now loads the injection classifier at startup and quarantines documents it flags (`GUARDRAIL_DOCUMENT_INJECTION_THRESHOLD`, default 0.5); the worker needs the same model download as the API.
- Name model (D-0209, D-0210): the ingestion worker and the API find person names only with the local model `Jean-Baptiste/roberta-large-ner-english` (about 1.3 GB on disk, 1.4 GB of memory in each process). The image bakes it; a host-run process downloads it on first start (leave `HF_HUB_OFFLINE` unset that time). Terms that are still masked wrongly go in `PII_ALLOW_TERMS`. Live test: `tests/integration/test_person_names_live.py`.
- Guardrails telemetry (NFR-GRD-03): metrics `guardrail_checks_total{rail,verdict}` (verdict `pass`, `block`, `drop`, `error`, `cancelled`) and `guardrail_check_seconds{rail}` on `/metrics`; Grafana dashboard "Guardrails" (`monitoring/grafana/dashboards/guardrails.json`); one Langfuse span per rail (`guardrail.<rail>`; its verdict only with the content flag). Live latency run: `tests/integration/test_guardrails_latency_live.py` (50 turns, input rails p95 <= 300 ms; prints p50/p95 with `-s`).
- Department access (spec 013, ADR-0009): the API seeds departments at startup from `backend/app/modules/access/seeds/finance.json` (Retail Banking, Loans & Credit, Payments, HR; another file with `ACCESS_SEED_FILE`) plus the system departments Org-wide and Unassigned, and creates one Qdrant collection per department (`<QDRANT_COLLECTION>_<department id>`). Existing `admin` users are Super Admin; other users see nothing until a Super Admin or Dept Admin adds them: `PUT /departments/{id}/members {user_id, role}` (`dept_admin`, `contributor`, `viewer`). `POST /documents` now needs form field `departments` (one or more ids, repeatable) and optional `classification` (`public`, `internal` default, `confidential`); Drive folders and imports take `department_ids` and `classification`. `PATCH /documents/{id}/access` moves a document between departments. Chat and `POST /retrieval/search` take optional `departments` (list of ids, or `"all"` for the Super Admin); default is every department of the caller plus Org-wide. `GET /access/me` returns the caller's departments and CASL-shaped permission rules for the frontend. Membership changes take effect within `ACCESS_CACHE_TTL_S` (max 30).
- Department access upgrade (once, after `alembic upgrade head`): documents that existed before spec 013 are tagged Unassigned and are not searchable until a Super Admin runs `POST /documents/migrate-legacy-chunks`, which copies the old `chunks` collection to each document's current departments (Unassigned unless re-tagged since the upgrade) without re-embedding and skips deleted documents; the job result gives `copied`, `skipped` and `legacy` (`copied + skipped == legacy`). The old collection is kept; drop it by hand only after checking the counts.
- Super Admin search scope (FR-ACC-05, D-0130): `POST /retrieval/search` and chat messages without `departments` cover the caller's own departments plus Org-wide, for a Super Admin too. Send `"departments": "all"` (or a list) to search wider; that is audited.
- Department access audit (FR-ACC-18): cross-department searches, Super Admin chat reads (`GET /admin/conversations`, `GET /admin/conversations/{id}/messages`), membership and classification changes, department create/archive/purge and denials are security events (`GET /admin/security-events?rail=access`) and counted in `access_events_total{kind,verdict}`; Grafana dashboard "Access" (`monitoring/grafana/dashboards/access.json`).
- First `uv sync` / image build downloads ~2.6 GB (Docling, CPU-only PyTorch on Linux; D-0043).

The backend reads process env only, never `.env` implicitly; pass it with `uv run --env-file ../.env` (L-0002).
- Contextual injection risk (spec 015, D-0142): ingestion rates each document Benign / Suspicious / Malicious. Rules and the ProtectAI score pick candidates; the chat LLM judges the uncertain band (excerpts PII-redacted when the LLM is remote; the judge's reason is always redacted before storage). Suspicious documents stay `ready` with a risk flag and a security event, and an Admin can quarantine them (`POST /documents/{id}/versions/{vid}/quarantine`) or clear the flag (`POST /documents/{id}/versions/{vid}/mark-safe`, spec 021; apply migration 0017 and restart the worker); Malicious ones are quarantined. The check report says "Not fully checked" (`incomplete`) when a document is Suspicious only because the judge cap was reached or the judge failed. Settings: `GUARDRAIL_RISK_LOW`, `GUARDRAIL_RISK_HIGH`, `GUARDRAIL_RISK_CONTEXT_TOKENS`, `GUARDRAIL_RISK_MAX_JUDGED`, `GUARDRAIL_RISK_JUDGE_TIMEOUT_S`.
- Contextual chunking (spec 016, D-0147): each chunk gets an LLM context note before embedding. With local Ollama, set a small model and a window that holds the whole document: `CHUNK_CONTEXT_MODEL=qwen2.5:1.5b-instruct` (`ollama pull` it), `CHUNK_CONTEXT_NUM_CTX=32768`, `CHUNK_CONTEXT_DOC_TOKENS=28000`, `CHUNK_CONTEXT_CONCURRENCY` equal to `OLLAMA_NUM_PARALLEL` (e.g. 2), `CHUNK_CONTEXT_TIMEOUT_S=300`. `CHUNK_CONTEXT_ENABLED=false` uses heading paths only (fast). Spreadsheets (XLSX) always use heading paths (D-0189). `CHUNK_SEMANTIC_ENABLED` stays false (D-0153).
- Answer-quality evaluation (spec 017): the API seeds golden set `fintech-risk-golden` v1 at startup. Super Admin routes under `/admin/eval` (golden sets, runs, `runs/{id}/report?baseline=&format=md`); the worker runs them (`EVAL_RUN_CONCURRENCY`, default 1). The judge is always local Ollama: `ollama pull qwen2.5:7b-instruct` (`EVAL_JUDGE_MODEL`). From fintech-eval: `python evaluate.py answers --save-baseline`, later `--gate`. `EVAL_JUDGE_TRUSTED=true` only after `judge_agreement.py` holds (D-0158). Online sampling (`EVAL_ONLINE_SAMPLE_RATE`, `EVAL_ONLINE_SWEEP_MINUTES`) feeds the `eval_online_score` gauge.
- Table questions (spec 018): apply migration 0015 (`make api` does it) and restart the worker. Its sweep then stores the tables of every existing document, without new embeddings; `POST /documents/{id}/reindex` does it for one document at once. Uploaded XLSX files whose formulas were never calculated need a new upload, because their values are filled in when the file is parsed. Settings: `TABLE_QUERY_ENABLED`, `TABLE_CANDIDATES`, `TABLE_MAX_ROWS`, `TABLE_MAX_STORED_ROWS`, `TABLE_QUERY_TIMEOUT_MS`. Metrics: `tables_questions_total{outcome}`, `tables_question_duration_seconds`.
- Parent-child chunks (spec 018): off by default. `CHUNK_PARENT_CHILD_ENABLED=true` makes the sweep index every document again with `CHUNK_CHILD_TOKENS` inside `CHUNK_PARENT_TOKENS`; turning it off does the same back.
- Graph questions (spec 019): apply migration 0016. Off for every department until a Super Admin turns one on: `GET /admin/graph/departments` shows the switch and progress, `PUT /admin/graph/departments/{id}` with `{"enabled": true}` starts extraction in the worker (`false` removes that department's graph). Extraction uses `GRAPH_EXTRACT_MODEL` (Ollama, empty = `LLM_MODEL`), `GRAPH_BATCH_CHUNKS` chunks at a time; results are cached, so a restart continues. Neo4j must run; without it chat and indexing still work. Metrics: `graph_questions_total{outcome}`, `graph_chunk_extract_seconds`.
- Rerank and redaction (D-0152, D-0153): `RERANK_TIMEOUT_S` defaults to 2.0 s (measured Cohere p95 1.49 s); a Cohere trial key allows 10 calls/min, so pace fintech-eval with `--pace 7`. `PII_ALLOW_TERMS` lists firm/product terms (comma-separated, whole words) never redacted as PII, e.g. `Meridora` for the fintech-eval corpus.
- Review of personal data (spec 023): `PII_REVIEW_ENABLED=true` makes every new upload wait until its uploader approves the masked text under `/privacy/reviews`; it needs `PII_DATA_KEYS`, or the API and the worker refuse to start. Keep it off until the frontend has the review page. Before the first use run `make migrate` and restart the API and the worker. `PII_REVIEW_OVERDUE_DAYS` (7), `PII_LLM_MAX_CALLS` (20 per document) and `PII_LABEL_MIN_CONFIDENCE` (0.7) can be changed; keep `PII_LLM_TRUSTED=false` unless your model passes [the label check](evaluation/pii/README.md), which `qwen2.5:7b-instruct` does not. Turned off again, documents that already wait can still be reviewed.
- Retrieval tracing (D-0148, D-0149): each search is a Langfuse `retrieval.search` span with `encode`/`hybrid`/`rerank`/`mmr` children; with `LANGFUSE_TRACE_CONTENT=true` (refused in prod) every span, guardrail checks included, shows its input, its output and what it is for (`metadata.about`, D-0176). Restart the API and worker after changing the flag; traces recorded before stay as they were.

## 2. Start the stack (day-to-day)
Three commands, three terminals. Backend runs on the host with reload; backing services run in Docker.

| # | Terminal | Command | What it does |
|---|---|---|---|
| 1 | any | `make infra` | Postgres, Redis, Qdrant, Neo4j, MinIO, ClamAV, daily backup (waits until healthy) |
| 2 | api | `make api` | `uv sync`, `alembic upgrade head`, uvicorn with reload on :8000 |
| 3 | worker | `make worker` | One process with three queues, so files become searchable while others are still being parsed or graphed (D-0175, D-0183): parsing (also Drive, evaluation), indexing (also tables, deletes, department changes) and graph. One job at a time in each: `WORKER_PARSE_JOBS`, `WORKER_INDEX_JOBS`, `WORKER_GRAPH_JOBS` |

```bash
curl localhost:8000/health   # check
make down                    # stop every container (data kept); wipe data: docker compose down -v
```
- Use another env file: `make api ENV_FILE=../.env.local` (path relative to `backend/`).
- ClamAV downloads signatures on first start (a few minutes; kept in the `clamav-data` volume). It uses the multi-arch `clamav/clamav-debian` image (L-0012).

Frontend lives in the sibling repo `frontend` (D-0028); clone it next to `backend`. Node 22, fourth terminal; `/api/health` is proxied to `API_URL` (default `http://localhost:8000`):
```bash
cd ../frontend
cp .env.example .env   # optional; only API_URL
npm ci
npm run dev            # http://localhost:3000 shows backend health
```

### Everything in Docker (alternative)
```bash
make up                         # api, worker, frontend + backing services
curl localhost:8000/health      # API_PORT
open http://localhost:3001      # FRONTEND_PORT
```
The api container runs `alembic upgrade head` on start. Inside Compose, api/worker use in-network addresses (`postgres:5432`, ...), not the `*_URL` values in `.env`. Core memory limits sum to under 10 GiB (`make check-compose`, AC-FND-15, D-0044; worker 3g, one ingestion job at a time, D-0055); the image includes Docling's models, so the worker never downloads at runtime; give Docker Desktop at least that much memory.

### Observability (optional)
| Command | Starts | Open |
|---|---|---|
| `make observability` | Langfuse + ClickHouse (heavy) | http://localhost:3010 (`LANGFUSE_PORT`): create a project, put its keys in `.env` |
| `make monitoring` | Prometheus, Grafana, Loki, cAdvisor, OTel collector | http://localhost:9090/targets (Prometheus), http://localhost:3002 (Grafana, `admin` / `GRAFANA_ADMIN_PASSWORD`) |

Monitoring notes:
- Send api/worker spans: in Docker set `COMPOSE_OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318` in `.env`; on the host set `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318` (`OTEL_HTTP_PORT`).
- Logs in Grafana → Loki: `{service_name="api"}` (also `worker`, `frontend`). The collector tails Docker `json-file` logs, so only containerised services ship logs.
- Spans are received and counted; no trace UI yet (ADR-0004).

### Ports
| Service | Host port (default) | Notes |
|---|---|---|
| Postgres 18 | 5433 | `rag` database |
| Redis 7 | 6380 | Arq queue |
| Qdrant | 6333 | Dashboard: http://localhost:6333/dashboard |
| Neo4j 5 | 7474 (browser), 7687 (bolt) | http://localhost:7474 |
| MinIO (S3) | 9000 | buckets `documents`, `langfuse`; user `minio` / `MINIO_ROOT_PASSWORD`; console (9001) not exposed |
| ClamAV (clamd) | 3310 (`CLAMAV_PORT`) | malware scan before parsing (FR-ING-08) |
| api | 8000 | `/health`, `/metrics` |
| frontend | 3001 | built from `FRONTEND_DIR` (default `../frontend`) |
| Langfuse (profile) | 3010 | ClickHouse internal only; uses core MinIO |
| Prometheus / Grafana / Loki / OTLP (profile `monitoring`) | 9090 / 3002 / 3101 / 4318 | cAdvisor internal only |

### MinIO console and parsed documents (optional, local only)
The shared Compose keeps the MinIO console (9001) closed. To open it on your machine, create a git-ignored `docker-compose.override.yml` in the repo root; Compose loads it automatically, so every `docker compose up` then starts the console too:
```yaml
services:
  minio:
    command: -c 'mkdir -p /data/langfuse /data/documents && minio server --address ":9000" --console-address ":9001" /data'
    ports:
      - "127.0.0.1:9001:9001"
```
```bash
docker compose up -d --wait minio   # console at http://localhost:9001, user minio / MINIO_ROOT_PASSWORD
# To close it again: delete docker-compose.override.yml and run the same command.
```
Without the console, list and read the redacted `parsed.json` (FR-ING-11) with `mc` inside the container (it has no `grep`, so filter on the host):
```bash
docker compose exec -T minio sh -c 'mc alias set local http://localhost:9000 minio "$MINIO_ROOT_PASSWORD" >/dev/null && mc ls -r local/documents' | grep parsed.json
docker compose exec -T minio sh -c 'mc alias set local http://localhost:9000 minio "$MINIO_ROOT_PASSWORD" >/dev/null && mc cat local/documents/<path>/parsed.json' | python3 -m json.tool
```


## 3. Checks
```bash
make verify                # everything: docs, boundaries, compose budget, backend (ruff, mypy,
                           # pytest, pip-audit), frontend (frontend make verify; skipped if absent)
                           # needs network (audits) and `npm ci` done in frontend
make verify-integration    # backend integration tests against the Compose backing services
make verify-integration ENV_FILE=../.env.example   # as CI does
```

## Retention, backup and restore

Spec: [020](../.project/specs/020-operations/spec.md).

- **Retention:** the worker deletes a conversation `CONVERSATION_RETENTION_DAYS` (90) after its last message, with its ratings and scores. `0` switches this off.
- **Backup:** the `backup` service (part of `make infra`) writes one backup a day to `BACKUP_DIR` (`./backups`) and keeps `BACKUP_KEEP_DAYS` (7 days, and always the newest three). `make backup` makes one now. `docker compose ps backup` shows `unhealthy` when the newest is older than 26 hours; `docker compose logs backup` says why.
- **Encryption key:** set `PII_DATA_KEYS` (`openssl rand -base64 32`) to encrypt original files and review copies in MinIO (spec 023). Store the key somewhere else than the backups, before you set it: a lost key means lost original files. Files stored earlier are encrypted by `POST /documents/encrypt-originals` (Admin), which can be repeated; backups made before that still hold them unencrypted. To change the key, put the new one first and keep the old one in the list. Going back to a blank value makes encrypted files unreadable until the key is set again.
- **What is in it:** the app's Postgres schema and the stored documents. Not in it: `.env` (keep a copy: without `GDRIVE_TOKEN_KEY` a restored Drive connection cannot be read, and without `PII_DATA_KEYS` neither can encrypted files), Langfuse, metrics, and the search index and graph, which are rebuilt.
- **Keep a copy elsewhere:** the folder is on the same disk as the data, and it holds personal data and password hashes.
- **Restore:** stop the API and the worker, then `make restore STAMP=<name>`. It replaces everything with that backup and asks for its name first. Start both again; the worker rebuilds the search index and the graph (as long as the first indexing took).

## Compare chunking settings

With the documents of the golden set ingested, from `backend/`:

```bash
uv run --env-file ../.env python ../scripts/chunk-benchmark.py
```

It writes nothing to the app's stores. Results so far: `decisions.md`, D-0180.

## Integration tests without losing your data

`make verify-integration` empties the database that `.env` names. To run the tests, or some of them, on throwaway stores of the same containers, from `backend/`:

```bash
uv run --env-file ../.env python ../scripts/isolated-tests.py tests/integration/test_worker_live.py
```

Two of these can run at once with different `--redis-db` numbers (2 to 15).

## End-to-end check on real bank documents

`docs/retail-banking-real/` holds 12 published bank and regulator documents (`SOURCES.md` lists where they come from). The questions are in `docs/evaluation/retail-banking/`: a JSONL file for the scripts and the Evaluation page, and an Excel sheet with the same questions for testing by hand in the chat.

The two variables in front keep all text on this machine: no Anthropic and no Cohere call. Without Cohere there is no reranking. From `backend/`, with the backing services and Ollama running:

```bash
LLM_PROVIDER=local COHERE_API_KEY= uv run --env-file ../.env python ../scripts/ingest-folder.py \
  ../docs/retail-banking-real --department "Retail Banking"
LLM_PROVIDER=local COHERE_API_KEY= uv run --env-file ../.env python ../scripts/rag-e2e-check.py \
  ../docs/retail-banking-real ../docs/evaluation/retail-banking/retail-banking-golden.jsonl \
  --department "Retail Banking"
```

The first command skips files the department already has. The second compares the stored text with the original files, checks the chunks, asks every question and fails below its limits. `--answers` also asks the agent and stores an evaluation run; this is slow on a local model. In Langfuse, filter by the session name the script prints.
