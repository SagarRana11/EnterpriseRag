# Learnings

Institutional knowledge: what the agent and developer discovered while building, so mistakes are not repeated. This does not train any model; it is context for future sessions (D-0020).

Rules: add an entry when something surprised you, cost time, or a wrong assumption was corrected. One entry per lesson, newest first. Keep entries short and actionable. Never delete; mark obsolete ones `Obsolete (date): reason`.

Format:
```
### L-0011 Cross-module FastAPI guards live in auth.service
Date: 2026-12-07    Area: architecture
What happened: Route guards (`get_current_user`, `require_user`, `require_admin`) are FastAPI dependencies, but other modules may import auth only via `service`/`schemas` (NFR-AUTH-03). Also FastAPI 0.165 nests included routers (`_IncludedRouter`), so `app.routes` no longer lists APIRoutes.
Lesson: Keep HTTP guard deps in `auth.service` (public surface) rather than `api.py`; test route protection behaviourally (sweep `/openapi.json` paths) instead of introspecting routes.
Refs: Auth/require-user/006, backend/tests/unit/test_auth_guard.py

### L-NNNN <title>
Date: YYYY-MM-DD    Area: <tooling | testing | architecture | process | library:<name> | ...>
What happened: ...
Lesson: <what to do differently>
Refs: <task IDs, commits, files>
```

---

### L-0027 The tracing SDK sends exception messages by itself
Date: 2026-12-24    Area: security
What happened: with content tracing off, spans still carried the full text of any exception that passed through them, because OpenTelemetry records it when the span context closes. A SQLAlchemy message quotes its parameters, so words of a question could have left. The fake client did not show it.
Lesson: end the span before re-raising, send only the type name, and test "nothing leaves" on the real SDK with an in-memory exporter. Still open for request spans: TD-0081.
Refs: Observability/content-trace/002, app/core/tracing.py, app/core/telemetry.py

### L-0026 Evidence made from another record must be checked against that record
Date: 2026-12-24    Area: security
What happened: the graph route checked that the document supplying a passage was still readable, but printed the title of a second document beside its code. After a re-tag to confidential that title was still shown. The first tests missed it because they only re-tagged the document that owned the passage.
Lesson: for every string in an answer, ask which record it came from and check access to that record. Write the leak test for the second-hand value, not only for the main one.
Refs: Graph/agent-route/005, test_graph_live (BR-GRF-02)

### L-0025 Derived stores: record what is written, not what is wanted
Date: 2026-12-24    Area: architecture
What happened: the graph state row saved the wanted departments even when the Neo4j write had failed, so the sweep saw no difference and never repaired it. A row written only after the Neo4j commit left nodes behind when the worker stopped in between.
Lesson: with two stores and no shared transaction, save the state before the write (naming all places that may hold data), save the final place after it, and store a fingerprint of the input so a rebuilt input counts as a change.
Refs: Graph/jobs/003, test_graph_live (FR-GRF-08)

### L-0020 Live tests that read queued Arq jobs need their own queue
Date: 2026-12-11    Area: testing
What happened: the chunking API and e2e live tests read jobs from the shared `arq:queue`. The owner's dev worker (`arq app.worker.WorkerSettings`), running on the same Redis, sometimes took the index job first, so the tests failed intermittently with "index:<id> not queued". Separately, an old 1536-dim `chunks` Qdrant collection, left over from before D-0075, made worker startup fail the EMBED_DIM check; it was empty and recreated with owner approval.
Lesson: any live test that enqueues through the API or worker and then reads the job must patch `app.core.queue.create_queue` (and its own pool) to a unique `default_queue_name`, as `test_worker_live` does. After changing the embedding provider or dim, recreate the Qdrant collection.
Refs: Chunking/api/007, Chunking/e2e/008, tests/integration/test_chunking_{api,e2e}_live.py, D-0075

### L-0019 Task ids must be three digits; tests must open sessions like the app
Date: 2026-12-09    Area: tooling
What happened: a task id `011a` was not parsed as a task by check-trace, so its fields attached to task 011 and broke trace. Separately, a live test using `AsyncSession(engine)` failed with `MissingGreenlet` after commit, because the app opens sessions with `expire_on_commit=False`.
Lesson: number inserted tasks with the next free NNN; in live tests open `AsyncSession(..., expire_on_commit=False)` as `api.py` does.
Refs: scripts/check-trace.py, backend/tests/integration/test_ingestion_e2e_live.py

### L-0017 Host-only tests hid that Docling could not load models in the image
Date: 2026-12-08    Area: library:docling
What happened: Docling downloads its layout/table/OCR models from Hugging Face on first use. On the host this worked silently; in the worker image the non-root user has no writable home, so every PDF parse failed (`PermissionError: /home/app`). Found only when measuring memory in the container.
Lesson: Bake model artifacts into the image at build (`docling-tools models download ... -o /opt/docling-models`, `DOCLING_ARTIFACTS_PATH`, `HF_HUB_OFFLINE=1`) and run at least one real document through the built worker container before closing a task that adds a model.
Refs: Ingestion/pii-redaction/010, backend/Dockerfile, TD-0023

### L-0016 Fakes hide expired-row reads after rollback (L-0014 again)
Date: 2026-12-07    Area: testing
What happened: Ingestion/008 read `version.status` and sweep rows after `rollback()`; all 13 unit tests with the fake repository passed, and only the live Postgres test raised `MissingGreenlet` (two places).
Lesson: Any code path that calls `rollback()` and then touches ORM rows needs a live (SQL) test, or copy the values before rolling back. Grep new code for `rollback()` and check what follows it.
Refs: Ingestion/pipeline-job/008, backend/app/modules/ingestion/{pipeline,jobs}.py, L-0014

### L-0015 Validate redirect targets with the URL parser, not string checks
Date: 2026-12-07    Area: security:frontend
Recorded in [RAG_FRONTEND LEARNINGS](../../frontend/.project/LEARNINGS.md).

### L-0014 Rollback expires ORM rows even with `expire_on_commit=False`
Date: 2026-12-07    Area: library:sqlalchemy
What happened: The duplicate-upload path released its row lock with `rollback()` and then read the version row; async SQLAlchemy tried to lazy-load the expired attributes and raised `MissingGreenlet`. Unit tests with an in-memory fake repository did not catch it.
Lesson: Build response models before `rollback()`; cover every repository-backed branch with at least one live integration test.
Refs: Ingestion/upload-api/005, backend/app/modules/ingestion/service.py

### L-0013 boto3 upload memory is not bounded by `max_concurrency` alone
Date: 2026-12-07    Area: library:boto3
What happened: Streaming a 48 MiB non-seekable object through `upload_fileobj` peaked at 56 MiB: s3transfer queues up to `max_in_memory_upload_chunks` parts (default 10 x chunk size). The option is not a boto3 `TransferConfig` constructor argument (TypeError).
Lesson: Set `config.max_in_memory_upload_chunks` as an attribute after construction; prove bounded memory by measuring peaks at two object sizes (tracemalloc), not by reading config.
Refs: Ingestion/object-store/004, backend/app/modules/ingestion/storage.py

### L-0012 Official `clamav/clamav` image has no arm64 build
Date: 2026-12-07    Area: tooling
What happened: `docker pull clamav/clamav:1.5` failed on Apple Silicon ("no matching manifest for linux/arm64/v8"); the Alpine image is amd64-only.
Lesson: Use `clamav/clamav-debian` (multi-arch). Its `/init` maps `CLAMD_CONF_<Key>` env vars into clamd.conf; set `ConcurrentDatabaseReload no` to avoid ~2x memory on signature reload. Read `memory.stat` anon vs file before judging a cgroup peak: peaks at the limit can be reclaimable page cache.
Refs: Ingestion/compose-budget/001, docker-compose.yml

### L-0010 Docker daemon log driver may be `local`, not `json-file`
Date: 2026-12-05    Area: tooling
What happened: The collector's filelog receiver read nothing: this Docker daemon defaults to the binary `local` driver, so no `*-json.log` files exist.
Lesson: Set `logging: driver: json-file` explicitly on services whose logs must be tailed; check `docker info --format '{{.LoggingDriver}}'`.
Refs: Foundation/monitoring-profile/012, docker-compose.yml

### L-0009 Verify image tags exist before pinning
Date: 2026-12-05    Area: tooling
What happened: A guessed `minio/minio:RELEASE...` tag failed to pull; Docker Hub `minio/minio` no longer exists. Fixed by pinning a digest of an image already proven locally.
Lesson: Pin only tags/digests confirmed by a pull or a working local container (C-AI-1); never guess release tags.
Refs: Foundation/compose-stack/009, docker-compose.yml

### L-0008 OTel FastAPI `excluded_urls` matches the full URL
Date: 2026-12-05    Area: library:opentelemetry
What happened: `^/metrics$` did not exclude `/metrics`; patterns are regex-searched against `http://host/metrics`.
Lesson: Anchor only the end (`/metrics$`) and cover exclusions with a span test.
Refs: Foundation/instrumentation/011, backend/app/core/telemetry.py

### L-0007 OTel global provider needs a fresh `Once` to reset in tests
Date: 2026-12-04    Area: library:opentelemetry
What happened: Restoring `trace._TRACER_PROVIDER_SET_ONCE` by reference did not undo Langfuse's provider takeover; the `Once` object is mutated in place.
Lesson: In tests, monkeypatch `_TRACER_PROVIDER` and replace `_TRACER_PROVIDER_SET_ONCE` with a new `Once()`; verify with a follow-up assertion.
Refs: Foundation/langfuse-tracing/006, TD-0012, backend/tests/unit/test_tracing.py

### L-0006 FastAPI `app.routes` hides included routers' paths
Date: 2026-12-04    Area: library:fastapi
What happened: A test checking `"/health" in {r.path for r in app.routes}` failed: this FastAPI version wraps included routers as `_IncludedRouter` without `path`.
Lesson: Assert routes via `app.openapi()["paths"]` (or call the endpoint), not `app.routes`.
Refs: FND-003, backend/tests/unit/test_health.py

### L-0005 Read-only reviewer agents cannot act as Evaluator
Date: 2026-12-03    Area: process
What happened: FND-002 evaluator ran as a read-only reviewer agent type; it could not run commands and reported unverified (and one false) findings.
Lesson: Run the Evaluator as a `general-purpose` subagent with Bash so it re-runs verification itself.
Refs: FND-002, CLAUDE.md

### L-0004 `git checkout -- <file>` drops unstaged edits
Date: 2026-12-03    Area: tooling
What happened: Restoring a file after an experiment reverted it to the staged version, losing unrelated fixes made after staging.
Lesson: Back up to the scratchpad (or `git stash`) before experiments; restore from the backup, not from the index.
Refs: FND-002

### L-0003 pydantic-settings needs `type: ignore[call-arg]` under mypy strict
Date: 2026-12-03    Area: library:pydantic-settings
What happened: `Settings()` with required fields fails mypy (`Missing named argument`) because no pydantic mypy plugin is configured; a reviewer wrongly flagged the ignore as unused.
Lesson: Keep the ignore (or enable the pydantic mypy plugin); prove such claims by removing the line and running mypy.
Refs: backend/app/core/config.py, FND-002

### L-0002 Settings must not read `.env` files implicitly
Date: 2026-12-03    Area: testing
What happened: `env_file=".env"` would let a developer's local `.env` and shell vars leak into config tests.
Lesson: Settings read process env only; tests clear env vars case-insensitively; local runs use `uv run --env-file ../.env`.
Refs: FND-002

### L-0001 Starlette TestClient wants `httpx2`
Date: 2026-12-03    Area: library:starlette
What happened: Using `httpx` with `starlette.testclient` raises a deprecation warning.
Lesson: Use `httpx2` as the test dependency (D-0014).
Refs: backend/pyproject.toml

### L-0018 Logging `extra` keys must not clash with LogRecord attributes
Date: 2026-12-08    Area: logging
What happened: a security event passed `created=<count>` in `extra`; `logging` raised `KeyError: "Attempt to overwrite 'created' in LogRecord"` and the sync crashed. Unit tests caught it only because the event ran in the tested path.
Lesson: prefix count/field names in `extra` (e.g. `files_created`); avoid `created`, `name`, `msg`, `args`, `module`, `filename`, `lineno`, `process`, `thread`.
Refs: Ingestion/gdrive-connector/011, connectors.py `gdrive_sync_completed`

### L-0019 Docling hides text that sits inside a picture
Date: 2026-12-13    Area: parsing
What happened: On a designed PDF (cards, banners), Docling labelled whole cards and title banners as pictures and attached their text (titles, numbers, descriptions) as picture children. `DoclingDocument.iterate_items()` defaults to `traverse_pictures=False`, so that text vanished from parsed output; the vision model then saw it in the crop and sometimes rewrote it as Mermaid.
Lesson: iterate with `traverse_pictures=True`, and before changing parse heuristics dump the raw items (label, level, bbox, picture children) for the problem document; the cause was not where the chunks suggested.
Refs: Figures/layout-structure/006, D-0093


### L-0020 Corpus-blind query rewrites swap terms for different meanings
Date: 2026-12-15    Area: agent
What happened: For "anatomy of a bike" over a motorcycle corpus, the L2 plan, expand and HyDE prompts (told to use "synonyms" / "different words") rewrote bike as bicycle. Retrieval pulled weak matches (best 0.56), the judge kept reporting the parts missing, and reformulate ("use different words") drifted further, so the answer ended partial after all retries.
Lesson: rewrite prompts see no corpus, so they must keep the user's key terms and only add related terms alongside them (`prompts.KEEP_TERMS`). Proper fix is grounding rewrites in a first-pass retrieval (domain hints); not done yet.
Refs: app/modules/agent/prompts.py, Agent/l2-graph


### L-0021 A commit chained after a check must be gated on the check's exit code
Date: 2026-12-17    Area: process
What happened: `make check-trace ...; git commit ...` ran in one shell call for the spec 013 planning docs. The trace check failed (BR-ACC-03 not covered by a task) but the commit still went in (e09a330), and a follow-up commit (a80ad0e) was needed.
Lesson: join the check and the commit with `&&`, or run the check alone and read its result before committing. A pipe to `tail` also hides the exit code (`set -o pipefail`).
Refs: e09a330, a80ad0e

### L-0022 A per-collection store needs every test and fixture to name its department
Date: 2026-12-17    Area: chunking, retrieval, tests
What happened: Moving Qdrant to one collection per department (ADR-0009) changed the vector store port (`upsert(department_ids, points)`, `hybrid(tenant, department, ...)`). 31 unit tests and 10 live test files broke in fakes and fixtures, not in the code under test: fakes kept the old signature, fixtures created or dropped the collection by the bare prefix, and an empty scope now returns nothing by design (NFR-ACC-02) so untouched tests silently found no hits.
Lesson: when a port gains a required key, change the shared fakes first (one `SCOPE`/`DEPT` constant per fakes file) and give live tests one helper for provisioning and cleanup (`tests/integration/access_live.py`). Deny-by-default means "no results" is a test smell to check, not a pass.
Refs: Access/collections-migrate/003, Access/scoped-retrieval/004

### L-0023 Presidio defaults are tuned for US prose, not tables or Indian identifiers
Date: 2026-12-20    Area: ingestion, guardrails
What happened: with no score threshold, context-free pattern guesses (0.01-0.05) were redacted; spaCy `en_core_web_sm` tagged codes (RSK-003) and spans across pipes ("Rs 4,99,000 | Closed") as PERSON, so anonymizing broke markdown rows. Presidio ships `InPanRecognizer`/`InAadhaarRecognizer` but does not load them by default.
Lesson: always set `score_threshold`, sanity-filter NER entities, analyse table cells alone, and test redaction on a clean, table-heavy document (count unchanged rows), not only on PII samples.
Refs: D-0138, tests/unit/test_core_guardrails_pii.py

### L-0024 An eval metric that checks a fixed line breaks when chunk layout changes
Date: 2026-12-22    Area: evaluation, chunking
What happened: fintech-eval `table_header_kept` read only line 2 of each table chunk. D-0138 put context lines before the table, so the `|---|` row moved to line 5 and the metric fell to 0.000 while the chunker was correct. Separately, the eval runner needs the backend venv (`httpx`) and `RAG_EMAIL`/`RAG_PASSWORD`, and integration tests that bump Alembic HEAD must update `test_migrations_live.HEAD`.
Lesson: inspect one real chunk before trusting a structural metric; anchor checks on content (first table row), not line numbers.
Refs: spec 016, Chunking2/eval-table-check/003


- 2026-12-22 (D-0147, D-0152, D-0153): Ollama's default 4096-token window silently cuts long prompts and defeats prefix caching; send `num_ctx` sized to the prompt. An index job's time limit must exceed its slowest step, and the sweep's stuck timer must exceed the job limit, or a slow document loops forever. Measure provider latency (Prometheus stage histograms) before picking timeouts. PII precision rules (capitalised multi-word PERSON, allow terms) trade recall: single-word names now pass to Cohere in queries.

- 2026-12-23: One local Ollama serving embeddings, contextual chunking and the 7B judge at the same time made embeddings time out, so 2 documents ended `index failed` and the eval baseline fell (indexed 0.818). Lesson: don't run judge or answer evals while a re-ingest is running; check `index_status` for every document before saving a baseline. Also, the API seeds the golden set at startup, so migrate the DB before starting the API.
Refs: spec 016 Chunking2/reindex-baseline/007, spec 017

- 2026-12-23 (D-0164): Langfuse SDK 5 needs a v4 server (score batches as arrays). Langfuse v4 runs in events_only mode: `GET /api/public/scores` and dataset-run reads return 404 while writes still work, and experiments live in ClickHouse `events_core` (`experiment_name`), not `dataset_run_items_rmt`. Lesson: check SDK/server version pairs when bumping the SDK, and verify v4 data in the UI or ClickHouse, not the old read APIs.
Refs: spec 017 Evaluation/live-run-agreement/005

- 2026-12-24 (spec 019): a graph test failed once with a Neo4j `ClientError`. Neo4j's debug log showed JVM pauses of 6.0 s and 4.1 s without garbage collection at that moment, against a 5 s query limit: the machine was starved by parallel test runs and local LLMs. Lesson: check `/logs/debug.log` in the container for `stop-the-world` before looking for a code fault, and run at most two container-backed test runs beside a local LLM.

- 2026-12-24 (D-0172): an embedding batch of 100 chunks takes 35 to 57 s on the local model, so with two documents at once it passed the 60 s request timeout, and the retry repeated chunking and all LLM contexts. Lesson: size `EMBED_BATCH` so a batch takes a small part of the timeout (16 took 3 to 6 s), and retry the failed request, not the whole job.

- 2026-12-24 (spec 020): a restore drill found what reading the script did not. `pg_dump --schema=public` writes `CREATE SCHEMA public`, so a restore must only drop the schema. `flock` on a mounted folder does not hold between two containers on Docker Desktop: two backups ran at once and one published the other's half written dump. Lesson: try a backup by restoring it into empty stores, and give each run its own folder instead of a lock.

- 2026-12-24: `.env.example` had two blank numbers and one value out of range, so a fresh copy could not start the app, while the test only compared key names. Lesson: test an example configuration by loading it.

- 2026-12-24: an evaluation run answered `no_info` 59 times because its departments did not include the one that holds the golden documents. Lesson: when every answer is "no information", check the scope of the run first.

- 2026-12-27 (spec 018): seven Evaluator rounds missed split tables because the tests used hand-written elements. Real Docling output puts logos, footnotes and merged labels as text between the parts, cuts rows at the page break and adds header columns. Lesson: take test input for parser consumers from real parsed files first, then write the small cases.

- 2026-12-28 (D-0188): a rule that keeps words the document also writes in lower case first unmasked real names, because `john.smith@example.com` holds them in lower case. Lesson: when a privacy rule learns from the text around it, take addresses and links out first, and test it with planted names inside real documents.

- 2026-12-29 (D-0194): a new account answers every route with 403 until its temporary password is changed, so a test that expects 403 for a role passes for the wrong reason. Lesson: change the password first, and prove in the same test that the account can do something.

- 2026-12-29 (D-0201): Docling's table model moves values between columns on wide tables with rotated headers, and the output still looks like a valid table. When reading PDF text directly, a raised footnote mark joins the number before it (`$0.04` and `1` became `$0.041`); PDFium's font size ignores the text matrix, so multiply both. Lesson: compare parser changes cell by cell with published PDFs before use, not only with the file that showed the fault.

- 2026-12-29 (D-0209): Presidio gives every spaCy name the same score (0.85), so no threshold separates "Joining Meridora" from a person, and four rounds of exception rules only moved the errors. Lesson: when a rule list keeps growing, measure a better model on the real documents. Also: strip table cells before a model reads them; padding was three quarters of the tokens.

- 2026-12-29 (D-0211): a caption in the wrong place hid that halves of a table were stored as whole tables; only comparing the SQL tables of all documents before and after showed it. Lesson: test a parser change on every document at hand and compare each consumer (sections, chunks, SQL tables), not only the parsed text.

- 2026-12-29 (D-0212): a blank spaCy pipeline gives Presidio empty lemmas, and Presidio compares context words with the lemmas, so scores near words such as "phone" would drop without any error. Lesson: fill the lemmas when the model goes, and compare the matches of all other types before and after.

- 2026-12-29 (D-0216): the chunk limit and "each part repeats the header" were both met, yet 601 of 602 chunks of a sheet had no column names, because the parser had put the group names of merged cells in the first row. Tests with one header row could not show it. Lesson: for tables, check on a real file that a value in any chunk can be read with its column name. Also: container-backed tests no longer run on push (D-0213), so run those of a module after changing it; a test broken by D-0189 stayed unseen for a day.

- 2026-12-29 (spec 023): splitting detection from masking passed 84 tests and a sample of 30 real texts, yet 25 of 447 real texts differed: Presidio joins neighbours with `^( )+$`, and `$` also matches before a last line break. Lesson: for a change that must keep the output, run old and new code side by side on every real text at hand, and replace a slow model that did not change with a cheap finder that marks far too much.

- 2026-12-30 (spec 023): code review of our own log calls found no personal data, but a search of all output after a full run did: two libraries logged chat messages and file names at INFO. Lesson: prove "never logged" by running the real path with invented names and searching logs, Redis, every table and every file for them.

- 2026-12-30 (spec 023): a passage from the graph can hold the title of another document, so "the hit comes from a reviewed document" did not mean "all its text was reviewed". Lesson: before trusting a text because of its source, check whether parts of it come from somewhere else.

- 2026-12-30 (spec 023): a test for a lock contained a line that evaluated the review by hand "if it was not looked at again", and so hid that the product never did it. Lesson: a test must not perform the step it is there to prove; when the state is not what the rule says, that is the finding. Also, a policy change must be compared by what it forbids, not only by what it changes by default.

- 2026-12-30 (spec 023): in-memory fakes ignore row locks, so no unit test could show that a policy save missed a review created while it ran. Lesson: every "nothing can happen in between" in a docstring needs a test on real Postgres that makes it happen.
