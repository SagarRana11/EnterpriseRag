# Spec: Ingestion core

Feature code: ING
Status: Approved (D-0196 adds FR-ING-19, task open; was Implemented with D-0067, D-0066, D-0064, D-0061; approved D-0041)
Approved by: sagar rana      Approved on: 2026-12-07 (D-0041)
Related ADRs: [ADR-0001](../../../docs/adr/0001-modular-monolith-module-boundaries.md)

## Objective
Get documents into the platform (roadmap milestone 3), tenant-ready (D-0032): upload and Google Drive sources, versioned storage, Docling parsing with OCR, ingestion guardrails. Output is parsed, redacted text per document version, ready for chunking (milestone 4). Interview answers: D-0037..D-0041.

## Problem
No way exists to add documents. Later milestones (chunking, retrieval, agent) need stored originals and parsed text with page/section structure.

## Scope
`ingestion` module: `documents` and `document_versions` tables; MinIO object storage per tenant prefix; Admin upload API (50 MB); Google Drive connector (Admin OAuth, manual + scheduled sync); background ingestion job in the worker (validate → malware scan → parse/OCR → injection scan → PII redaction → store parsed output); status tracking, retries, quarantine review; security events.

## Non-scope
Chunking, embedding, indexing (milestone 4). Audio/video (milestone 12). Table-aware parsing (milestone 10). Document ACLs, multiple tenants (Phase 2). Drive push notifications. Other connectors. Frontend admin UI (milestone 14). Platform-user access to documents (C-SEC-3).

## Functional requirements
- FR-ING-01: Migration creates `documents` (`id`, `tenant_id`, `title`, `source` ∈ {upload, gdrive}, `source_ref` (Drive file id, nullable), `active_version_id`, `created_by`, timestamps, soft-delete) and `document_versions` (`id`, `tenant_id`, `document_id`, `version` (int, 1..N), `object_key`, `filename`, `mime_type`, `size_bytes`, `sha256`, `status`, `error`, `attempts`, `pii_entities`, `quarantine_reason`, timestamps).
- FR-ING-02: Originals stored in MinIO under `tenants/{tenant_id}/documents/{document_id}/v{version}/original`; parsed output under `.../parsed.json`. Storage behind an adapter (C-ARCH-3).
- FR-ING-03: `POST /documents` (Admin, multipart) uploads a new document; `POST /documents/{id}/versions` uploads a new version of an existing one. Both return 202 with version id and enqueue an ingestion job.
- FR-ING-04: A new version becomes `active_version_id` only after it reaches `ready`; prior versions are kept (D-0037).
- FR-ING-05: Admin endpoints: list documents, get document with versions and statuses, download original of a version, soft-delete document, re-trigger ingestion of a `failed` version.
- FR-ING-06: Version status lifecycle: `pending` → `processing` → `ready` | `failed` | `quarantined` | `rejected`.
- FR-ING-07: Validation: extension allowlist and magic-byte MIME check for PDF, DOCX, PPTX, XLSX, CSV, HTML, MD, TXT; max 50 MB (`INGEST_MAX_BYTES`); invalid → 4xx at upload, nothing stored.
- FR-ING-08: Malware scan with ClamAV before parsing; detection → status `rejected`, object deleted, security event (D-0039).
- FR-ING-09: Docling parses all formats in FR-ING-07; scanned/image-only PDF pages go through OCR (RapidOCR, D-0040). Parsed output keeps page numbers and section headings for citations (milestone 5).
- FR-ING-10: Prompt-injection scan on parsed text (heuristic rules behind an adapter; classifier in milestone 7, D-0040); detection → status `quarantined` with reason; Admin can approve (continues to `ready`) or reject (D-0039).
- FR-ING-11: Presidio detects PII in parsed text; PII is redacted in stored parsed output; original in MinIO unchanged; detected entity types recorded in `pii_entities` (D-0039). Person names in documents are found by a local name model, not by spaCy; headings and terms stay as text (D-0209).
- FR-ING-12: Parse/OCR failures retry up to 3 times with exponential backoff, then status `failed` with a safe error message (D-0039).
- FR-ING-13: Google Drive connect: Admin completes OAuth; refresh token stored encrypted (`GDRIVE_TOKEN_KEY`); Admin registers Drive folders to sync.
- FR-ING-14: Drive sync: `POST /connectors/gdrive/sync` (Admin) and a scheduled worker poll (`GDRIVE_POLL_MINUTES`); new Drive files create documents; changed files (Drive modifiedTime/md5) create a new version; unchanged skipped. Files deleted or trashed in Drive are ignored: Drive is only a source; documents are deleted only by an Admin in the platform (D-0040). Google Docs/Sheets/Slides exported to DOCX/XLSX/PPTX.
- FR-ING-15: Security events: upload, malware rejected, quarantine, quarantine decision, Drive connect/disconnect, document deleted.
- FR-ING-16: `ingestion.service` exposes a typed interface for milestone 4 to read parsed output of the active version (C-ARCH-2).
- FR-ING-17 (amendment, D-0064): every `VersionOut` carries `checks`: one `CheckResult` (`name` ∈ {malware, parsing, prompt_injection, pii}; `result` ∈ {pending, passed, issue_found, not_run, failed}; safe `detail` or null) per ingestion check, computed from stored fields (no migration) per the mapping in [design](../../../docs/superpowers/specs/2026-12-09-upload-check-report-design.md). Details carry rule names and entity types only (NFR-ING-04).
- FR-ING-18 (amendment, D-0067): `GET /documents/{id}/versions/{vid}/parsed` (Admin, tenant-scoped) returns the version's redacted parsed.json as `ParsedDocument`; 404 when it does not exist (not parsed yet, failed, malware or Admin rejected) or cannot be read.
- FR-ING-19 (amendment, D-0196): `GET /connectors/gdrive/imports` (Admin, tenant-scoped) lists the picked files of the last day, newest first: `state` (queued, downloading, imported, unchanged, skipped, failed), a safe `reason` for a file that was not imported, and `document_id` once there is one. An import that stopped without an end is reported as failed.
- FR-ING-20 (amendment, D-0207; replaces the "no migration" part and the order of FR-ING-17): while a version is `processing`, `document_versions.current_step` names the check that runs now, and each step is committed before it starts together with the results of the steps before it. That check has the result `running`, earlier ones their own result, later ones `pending`. The list follows the pipeline order: malware, parsing, picture_description, prompt_injection, pii. A retry or a failure clears the step and the results of the run before it.
- FR-ING-21 (amendment, D-0211): a heading numbered "3.1" belongs to the section of the "3" before it, and "3.1.1" to that of "3.1", when the parser gave them the same level. It stays as it is without such a parent, when the parent is turned into text or a caption (FR-FIG-09), or when its number is not 1 to 3 above the one before it. A chapter ("5.") that is a display heading only by its height (FR-FIG-15) stays a sibling of the chapter before it. Levels that a document sets itself (Word, HTML) are kept.
- FR-ING-22 (amendment, D-0211): a caption that the parser links to a table but reads after it is placed just before that table when it is drawn above it on the same page. Any other caption stays where it was read.
- FR-ING-23 (amendment, D-0215): a heading that looks like a person's name (two to four capitalised words, no digits) and stands just above a signature line ("Signature of the employee", "Signed by", "Authorised signatory") on the same page is text, so what follows stays in the section before it.
- FR-ING-24 (amendment, D-0215): a PDF page without its own text whose text lines run up or down the page is turned by 90 or 270 degrees before parsing, in the direction that text recognition reads better. In doubt, or when this step fails, the page is parsed as it is. The stored original is not changed.

## Non-functional requirements
- NFR-ING-01: All rows, objects and jobs carry `tenant_id`; queries filter by caller's `tenant_id` (D-0032).
- NFR-ING-02: Upload streams to storage; API memory does not grow with file size.
- NFR-ING-03: ClamAV and MinIO run in core Compose; core memory limits total ≤ 10 GiB (AC-FND-15; cap raised by D-0042 then D-0044, superseding the D-0041 "tighten to 6 GiB" wording).
- NFR-ING-04: Document content, PII values and OAuth tokens never logged.
- NFR-ING-05: Other modules depend on ingestion only via `ingestion.service`/`ingestion.schemas`.

## Business rules
- BR-ING-01: Only Admins upload, view, download, delete documents or manage connectors (D-0037, C-SEC-3).
- BR-ING-02: Re-upload creates version N+1; versions are never overwritten (D-0037). Identical sha256 to the document's latest version creates no version; the existing version is returned with 200 (D-0040).
- BR-ING-04: Document deletion happens only by Admin action in the platform, never because of a source change (D-0040).
- BR-ING-03: Only `ready` versions are visible to downstream modules.

## User scenarios
Given an Admin, When they upload a 3 MB scanned PDF, Then 202 is returned, and the version reaches `ready` with OCR text and page numbers.
Given a ready document, When the Admin uploads a changed file to it, Then version 2 becomes active once ready; version 1 is kept.
Given a connected Drive folder, When a file changes in Drive and sync runs, Then a new version is ingested.
Given a file containing "ignore previous instructions…", When ingested, Then it is `quarantined` until Admin decision.

## Edge cases
Empty file; encrypted/password PDF (→ `failed`, no retry); extension/content mismatch; duplicate upload with same sha256 (no new version, BR-ING-02); Drive file deleted in Drive (ignored, BR-ING-04); OAuth token revoked (sync fails, security event); ClamAV down (version stays `pending`/retries, never skips scan).

## Error handling
400 invalid type, 413 too large, 403 non-Admin, 404 other tenant or missing, 409 re-trigger on non-failed version. Job errors stored as safe messages only.

## Security and permissions
Admin JWT on all endpoints (C-SEC-2). Tenant isolation by `tenant_id`. Malware scan mandatory before parse. OAuth tokens encrypted at rest. MinIO credentials via env (C-SEC-1).

## Acceptance criteria
- AC-ING-01: Admin upload of each supported format reaches `ready` with parsed text (integration test).
- AC-ING-02: Non-Admin gets 403 on every ingestion endpoint.
- AC-ING-03: Disallowed type and > 50 MB rejected; nothing stored.
- AC-ING-04: EICAR test file → `rejected`, object deleted, security event logged.
- AC-ING-05: Scanned PDF yields OCR text with page numbers.
- AC-ING-06: New version becomes active only when ready; old version kept and downloadable.
- AC-ING-07: Injection sample → `quarantined`; approve → `ready`; reject → `rejected`.
- AC-ING-08: PII sample → parsed output redacted; original unchanged; entity types recorded.
- AC-ING-09: Forced parse failure → 3 retries then `failed`; re-trigger works.
- AC-ING-10: Drive sync (mocked Google API) creates documents, new versions on change, skips unchanged.
- AC-ING-11: Other tenant's document returns 404.
- AC-ING-12: For each version state (pending, processing after scan, malware rejected, Admin rejected, failed, quarantined, ready with and without PII, ready after Admin approval) `checks` matches the design mapping, and no detail contains document text or PII values.
- AC-ING-13: Admin gets the parsed output of a parsed version (redacted text); 404 before parsing and for an unknown version; non-Admin 403.
- AC-ING-14: Every picked file is listed from the request on, and ends as imported, unchanged, skipped or failed; the last two carry a reason, and another tenant sees none of it.
- AC-ING-15: A reader polling a version during a run sees each check go from pending to running to its result, one at a time; a document rated malicious or suspicious never shows the injection check as passed; a run that starts over shows nothing of the run before it.
- AC-ING-16: "3.1" and "3.2" have "3." in their section path and "4.1" has "4."; restarted numbering, amounts, years and numbered cards are not nested under a wrong heading.
- AC-ING-17: A caption drawn above its table comes just before it in the parsed output; one below the table, on another page or already before it does not move.
- AC-ING-18: A name above a signature line is not a heading; a form title such as "Employee Declaration", a numbered heading, and a name with other text or a distant signature line below it stay headings.
- AC-ING-19: Only the sideways scanned page of a file is turned, in the right direction and on top of a rotation it already has; an upright file is passed on unchanged, and so is one where the step fails.
- AC-ING-12: `make check-compose` passes with the new services.

## Dependencies
Approved (D-0041): `docling`, `rapidocr` (OCR backend for Docling), `presidio-analyzer` + `presidio-anonymizer` + spaCy model, ClamAV container + client lib, MinIO in core Compose, `google-api-python-client` + `google-auth-oauthlib`, `boto3` or `minio` client, `cryptography` (token encryption).

## Open questions
None.
