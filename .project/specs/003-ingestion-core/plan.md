# Plan: Ingestion core (ING)

## Technical approach
All code in `app/modules/ingestion` (`api.py`, `service.py`, `schemas.py`, plus internal `models.py`, `repository.py`, `storage.py`, `pipeline.py`, `validation.py`, `scanners.py`, `parsing.py`, `redaction.py`, `gdrive.py`, `jobs.py`). Other modules use only `ingestion.service` / `ingestion.schemas` (NFR-ING-05). Admin guard from `auth.service.require_admin`; tenant from the current user (NFR-ING-01).

Adapters (C-ARCH-3), each a small Protocol with one real and one fake implementation: `ObjectStore` (S3 via `boto3`, fake in-memory), `MalwareScanner` (ClamAV via `clamd` socket, fake), `DocumentParser` (Docling + RapidOCR, fake), `InjectionDetector` (heuristic rules, D-0040), `PiiRedactor` (Presidio), `DriveClient` (Google API, fake).

S3 client: `boto3` (works with MinIO now and GCS interoperability/AWS later; `minio` lib is MinIO-only).

Pipeline (Arq job `ingest_version(version_id)`): load version → `processing` → ClamAV scan (infected → `rejected`, delete object, security event) → Docling parse (retry ≤3, backoff; encrypted PDF → `failed` without retry) → injection scan (hit → `quarantined`) → Presidio redact → write `parsed.json` → `ready` and set `active_version_id` if newer than current active.

## Affected modules
`ingestion` (new logic); `core/config.py` (settings); `main.py` (router); `worker.py` (jobs + cron for Drive poll); `docker-compose.yml` (MinIO in core, ClamAV, memory limits); `scripts/check-compose.py` if service list is hard-coded.

## Architecture changes (ADR links)
None beyond [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md). MinIO moves from `observability` profile to core; Langfuse keeps using it with its own bucket.

## Database changes
Revision `0003_ingestion`: `documents`, `document_versions` (FR-ING-01), `gdrive_connections` (tenant_id, encrypted refresh token, account email, created_by, timestamps), `gdrive_folders` (tenant_id, connection_id, folder_id, name, last_synced_at). Unique `(document_id, version)`; index `(tenant_id, sha256)`; unique `(tenant_id, source_ref)` where source = gdrive. Downgrade drops all four (non-destructive: new tables only).

## API / contract changes
- `POST /documents` (multipart), `POST /documents/{id}/versions`, `GET /documents`, `GET /documents/{id}`, `GET /documents/{id}/versions/{vid}/original`, `DELETE /documents/{id}`, `POST /documents/{id}/versions/{vid}/retry`, `POST /documents/{id}/versions/{vid}/quarantine-decision` (`approve`|`reject`).
- `GET /connectors/gdrive/auth-url`, `GET /connectors/gdrive/callback`, `DELETE /connectors/gdrive`, `POST/GET/DELETE /connectors/gdrive/folders`, `POST /connectors/gdrive/sync`.
- `ingestion.service.get_active_parsed(tenant_id, document_id)` and `list_ready_versions(tenant_id, since)` for milestone 4 (FR-ING-16).

## Settings (new, `.env.example`)
`S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET=documents`, `INGEST_MAX_BYTES=52428800`, `CLAMAV_HOST`, `CLAMAV_PORT=3310`, `INGEST_MAX_RETRIES=3`, `GDRIVE_CLIENT_ID`, `GDRIVE_CLIENT_SECRET`, `GDRIVE_REDIRECT_URI`, `GDRIVE_TOKEN_KEY` (Fernet key, required when Drive enabled), `GDRIVE_POLL_MINUTES=30`.

## Integration points
Postgres; MinIO (S3); ClamAV (clamd TCP); Arq/Redis; Google OAuth + Drive v3; `security` logger.

## Implementation sequence
001 → 002 → 003 → 004 → 005 → 006 → 007 → 008 → 009 → 010 → 011 → 012. 001 measures memory first because it can force an owner decision.

## Testing strategy
Unit tests with fakes for every adapter in `make verify`. Integration (`make verify-integration`): migration, MinIO round trip, ClamAV EICAR, Docling on small fixtures per format incl. scanned PDF, full pipeline. Drive uses a fake `DriveClient` (AC-ING-10, no real Google calls). Fixtures small (< 200 KB each) under `backend/tests/fixtures/ingestion/`. AC IDs in test names.

## Risks and trade-offs
- **Memory budget (blocking risk)**: Docling layout models + RapidOCR need ~1.5–2.5 GiB in the worker (now 512m); ClamAV ~1.2 GiB; MinIO ~256m. Estimated ~7.5 GiB before trims vs 6 GiB cap (D-0041). Task 001 measures real peaks; if trimming Neo4j/Qdrant/api/frontend cannot fit, stop and ask owner (options: raise cap, ClamAV in profile, separate parse worker).
- Docling pulls PyTorch: large image and slow CI install; CPU-only torch wheel index to limit size.
- Docling parse time for large scanned PDFs (minutes); Arq `job_timeout` set per job.
- Heuristic injection rules give false positives → quarantine noise; Admin approve path covers it.
- Presidio false negatives; redaction is best effort until milestone 7.
- OAuth callback needs browser flow; tested with fakes only, manual check documented.

## Open questions
None (D-0037..D-0041). Memory outcome of task 001 may raise one.
