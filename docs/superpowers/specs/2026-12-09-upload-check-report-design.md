# Design: Upload page with per-check report

Date: 2026-12-09. Owner: sagar rana. Status: Draft (awaiting owner approval).

## Intent
An Admin uploads a supported file from the browser and sees exactly which ingestion check found an issue: wrong type or size, malware, prompt injection, PII, or a parse failure. The report is read-only: it only informs; the Admin takes no actions on this page (owner, 2026-12-09).

## Goals
- Upload any supported format (PDF, DOCX, PPTX, XLSX, CSV, HTML, MD, TXT; max 50 MB) from the frontend.
- The backend states each check's result; the frontend only displays it (owner chose approach B).
- Results update as background processing runs, with no manual refresh.

## Non-goals
- Actions on findings: quarantine approve/reject, delete, retry, download (they exist in the API and stay for later admin-console specs).
- Changing what the checks do. PII is still redacted and does not block the document; injection still quarantines.
- Upload of a new version of an existing document.

## Anti-goals
- The frontend inferring results from raw fields (that was approach A, rejected).
- Leaking content: details carry entity types and rule names only, never PII values, document text or malware signatures (NFR-ING-04, C-SEC-3).

## Approaches considered
- A. Frontend-only mapping of `status`/`error`/`quarantine_reason`/`pii_entities`: no backend change, but the frontend guesses (e.g. cannot tell "not run" from "passed") and the rules live in two repos. Rejected.
- **B. Backend adds a computed `checks` list per version (chosen).** One source of truth, no migration.
- C. Upload waits for all checks: parsing/OCR can take minutes, so the request would time out. Rejected.

## Backend (amendment to spec 003, new IDs; spec stays Implemented, amendment approved separately)
- `VersionOut` gains `checks: list[CheckResult]`, returned by `GET /documents/{id}` (and therefore by the upload's follow-up polling). Computed from stored fields; no migration.
- `CheckResult`: `name` ∈ {`malware`, `prompt_injection`, `pii`, `parsing`}; `result` ∈ {`pending`, `passed`, `issue_found`, `not_run`, `failed`}; `detail`: short safe text or null.
- Pipeline order (pipeline.py): malware → parse → injection detection → PII redaction → then quarantine or ready. Redaction runs before the quarantine branch, so a quarantined version has a real PII result. Mapping:
  - `pending`/`processing`: all four `pending`, except malware `passed` once `attempts > 0` (the scan is skipped once a parse run has started). No per-check progress is stored; adding it would need a migration (call: not needed).
  - `rejected` with no `quarantine_reason` (malware): malware `issue_found` ("Malware detected"); the rest `not_run`.
  - `rejected` with `quarantine_reason` (Admin rejected after quarantine): malware and parsing `passed`; injection `issue_found` ("<rule> matched; rejected by Admin"); PII from `pii_entities`.
  - `failed` with `attempts > 0`: malware `passed`; parsing `failed` with the stored safe error; injection and PII `not_run`.
  - `failed` with `attempts == 0` (original missing during the scan): malware `failed` with the stored error; the rest `not_run` (Evaluator finding, 2026-12-09).
  - `quarantined`: malware and parsing `passed`; injection `issue_found` ("Prompt-injection rule matched: <rule>; awaiting Admin decision"); PII from `pii_entities`.
  - `ready`: malware, parsing `passed`; injection `passed`, or `passed` with "<rule> matched; approved by Admin" when `quarantine_reason` is set; PII `issue_found` ("PII redacted: <types>") when `pii_entities` is not empty, else `passed`.
- `checks` is on every `VersionOut`, so the document detail versions, `latest_version` and the quarantine-decision response all carry it (call: one contract everywhere). The upload page polls `GET /documents/{id}` and reads `latest_version.checks`.
- Wrong type or size is not in `checks`: the upload is refused at once (existing 4xx with a safe message), and the page shows that message.

## Frontend (new spec in RAG_FRONTEND, numbered 006)
- New Admin-only page `/upload`, linked in the sidebar; non-Admins see "Admins only".
- New proxy handlers: `POST` in `app/api/documents/route.ts` (today it only has `GET`) for multipart upload streamed through with `Authorization` only, and a new `app/api/documents/[id]/route.ts` `GET`, following the spec 005 proxy pattern.
- A drop zone or file picker; multiple files at once, each uploaded separately. A client-side pre-check on extension and size gives instant feedback; the backend remains authoritative.
- Each file gets a card with its name and size, then either the upload error, or a four-row checklist that polls `GET /api/documents/{id}` every 3 s until no check is `pending`.

```
report.pdf  (2.1 MB)                          Processing…
  ✓ Malware scan        passed
  ✓ Parsing             passed
  ⚠ Prompt injection    issue found: rule "jailbreak" (document quarantined)
  – PII                 not run
```

- Cards live for the page session only. Past uploads are visible on the Drive page's document list and in later admin-console specs.

## Left to the builder
- Polling backoff, timeout and stop conditions (proposed: 3 s, stop when nothing is pending or after 10 min with a "still processing" note).
- Exact wording and icons; CSS Modules as in D-0049.
- Upload progress bar (nice to have).

## Process
Backend: spec 003 amendment (FR-ING-17, AC-ING-12) → owner approval → one task with Evaluator. Frontend: spec 006 in RAG_FRONTEND → owner approval → tasks. Then plan via writing-plans.
