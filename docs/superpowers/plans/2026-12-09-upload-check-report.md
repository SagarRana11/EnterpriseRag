# Upload Check Report Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Admins upload files on a new `/upload` page and see, per file, what each ingestion check (malware, parsing, prompt injection, PII) found, as reported by the backend.

**Architecture:** The backend computes `checks` on every `VersionOut` from stored fields (pure function, no migration). The frontend proxies multipart upload and document detail, then renders and polls a checklist per file.

**Tech Stack:** FastAPI + pydantic (backend, `RAG_PROJ/backend`); Next.js route handlers + React + Vitest + CSS Modules (frontend, `RAG_FRONTEND`).

**Spec:** `docs/superpowers/specs/2026-12-09-upload-check-report-design.md`; RAG_PROJ spec 003 FR-ING-17 / AC-ING-12 (task Ingestion/check-report/014); RAG_FRONTEND `.project/specs/006-upload-report/spec.md` (FR/AC-WEBUPLOAD-*).

## Global Constraints

- Check names exactly: `malware`, `parsing`, `prompt_injection`, `pii`, in that order.
- Results exactly: `pending`, `passed`, `issue_found`, `not_run`, `failed`.
- Details carry rule names and entity types only; never document text, PII values or malware signatures (NFR-ING-04, C-SEC-3).
- No database migration.
- Supported uploads: `.pdf .docx .pptx .xlsx .csv .html .md .txt`, max 50 MB (52428800 bytes).
- Polling every 3 s; stop when no check is `pending` or after 10 min with "Still processing; check later".
- Proxies forward only `Authorization` (plus the multipart `content-type`); 401 without a token.
- Project gates: `make verify` in RAG_PROJ and in RAG_FRONTEND; Evaluator subagent once per batch (backend task 014 = batch 1, frontend tasks = batch 2); owner approves each commit.

## Review Focus

- Admin-rejected quarantine vs malware rejection: both `rejected`; must not show malware for the former → Task 1 test `test_ac_ing_12_admin_rejected_is_not_malware`.
- `failed` before any parse attempt (`attempts == 0`, e.g. missing original): malware must be `not_run`, not `passed` → Task 1 test row.
- Upload larger than the proxy's 5 s default timeout (50 MB over slow link) → Task 2 uses a 120 s timeout; test asserts the timeout argument.
- Backend 4xx on upload (415/413/422) shown verbatim on the card, not a generic error → Task 4 test `shows backend upload error`.
- Polling continues after unmount → Task 4 test asserts no fetch after unmount.

---

### Task 1 (backend, Ingestion/check-report/014): `checks` on VersionOut

**Files:**
- Modify: `backend/app/modules/ingestion/schemas.py` (add `CheckName`, `CheckState`, `CheckResult`; `VersionOut.checks`)
- Create: `backend/app/modules/ingestion/checks.py` (`compute_checks`)
- Modify: `backend/app/modules/ingestion/service.py:46-63` (`_version_out` sets `checks`)
- Test: `backend/tests/unit/test_ingestion_checks.py`; extend `backend/tests/unit/test_ingestion_api.py`

**Interfaces:**
- Produces: `CheckResult(name: Literal["malware","parsing","prompt_injection","pii"], result: Literal["pending","passed","issue_found","not_run","failed"], detail: str | None)`; `VersionOut.checks: list[CheckResult]` (always 4, fixed order); `compute_checks(status: VersionStatus, attempts: int, error: str | None, quarantine_reason: str | None, pii_entities: list[str]) -> list[CheckResult]`.

- [ ] **Step 1: Write failing tests** in `test_ingestion_checks.py`, one parametrized test `test_ac_ing_12_mapping` over `(status, attempts, error, quarantine_reason, pii) → [(name, result, detail)]`:
  - pending, 0 → all `pending`, details None
  - processing, 1 → malware `passed`; others `pending`
  - rejected, 0, "Rejected: malware detected", None → malware `issue_found` "Malware detected"; others `not_run`
  - rejected, 1, None, "Prompt-injection rule matched: jailbreak", ["EMAIL_ADDRESS"] → malware/parsing `passed`; injection `issue_found` "Rule jailbreak matched; rejected by Admin"; pii `issue_found` "PII redacted: EMAIL_ADDRESS" (named `test_ac_ing_12_admin_rejected_is_not_malware` as its own case id)
  - failed, 4, "Failed: the document could not be parsed" → malware `passed`; parsing `failed` with that error; injection/pii `not_run`
  - failed, 0, "Failed: the original file is missing" → malware `not_run`; parsing `failed`; rest `not_run`
  - quarantined, 1, None, "Prompt-injection rule matched: role_override", [] → injection `issue_found` "Rule role_override matched; awaiting Admin decision"; pii `passed`
  - ready, 1, [] → all `passed`, details None
  - ready, 1, ["PHONE_NUMBER","EMAIL_ADDRESS"] → pii `issue_found` "PII redacted: EMAIL_ADDRESS, PHONE_NUMBER" (sorted)
  - ready, 1, quarantine_reason "Prompt-injection rule matched: jailbreak" → injection `passed` "Rule jailbreak matched; approved by Admin"
  - Rule name = text after the last ": " in `quarantine_reason`.
  Plus API test `test_ac_ing_12_detail_has_checks` in `test_ingestion_api.py`: `GET /documents/{id}` → `latest_version.checks` has 4 items, names in order.
- [ ] **Step 2: Run** `cd backend && uv run pytest -k ac_ing_12 -q` → FAIL (import error).
- [ ] **Step 3: Implement** schemas + `compute_checks` in `checks.py` (pure, no I/O), call it in `_version_out`.
- [ ] **Step 4: Run** `uv run pytest -k ac_ing_12 -q` → PASS; `cd .. && make verify` backend steps green.
- [ ] **Step 5: Records:** fill task 014 Evidence, run the Evaluator (fresh `general-purpose` subagent), fix findings, set spec 003 back to `Implemented` with a decision row, update progress.md. Ask owner, then commit `feat(ingestion): add per-check report (Ingestion/check-report/014)`.

### Task 2 (frontend WebUpload/001): proxy routes

**Files:**
- Create: `RAG_FRONTEND/lib/upload/proxy.ts`, `lib/upload/proxy.test.ts`
- Modify: `app/api/documents/route.ts` (add `POST`)
- Create: `app/api/documents/[id]/route.ts` (`GET`)
- Create: `.project/specs/006-upload-report/tasks.md` (WebUpload/001..003, same format as spec 005 tasks)

**Interfaces:**
- Produces: `forwardUpload(request: Request): Promise<Response>` (POST multipart → backend `POST /documents`); document detail uses existing `forward(request, "/documents/" + id)`.

- [ ] **Step 1: Failing tests** in `proxy.test.ts` (mock `global.fetch`): no Authorization → 401 and fetch not called; with token → fetch called with `/documents`, method POST, headers exactly `authorization` + the request's `content-type` (multipart boundary kept), `duplex: "half"`, body is the request stream; backend 415 JSON relayed with status 415. Route test: `GET /api/documents/abc` forwards to `/documents/abc`.
- [ ] **Step 2: Run** `npm test -- lib/upload` → FAIL.
- [ ] **Step 3: Implement** `forwardUpload` via `backendFetch(path, init, 120000)` and `relay`; wire routes.
- [ ] **Step 4: Run** tests → PASS.

### Task 3 (frontend WebUpload/002): client pre-check

**Files:** Create `lib/upload/precheck.ts`, `lib/upload/precheck.test.ts`.

**Interfaces:** Produces `precheck(file: { name: string; size: number }): string | null` (null = ok; else message) and `ACCEPT = ".pdf,.docx,.pptx,.xlsx,.csv,.html,.md,.txt"`.

- [ ] **Step 1: Failing tests:** `a.PDF` 10 bytes → null (case-insensitive); `a.exe` → "Unsupported file type (.exe)"; no extension → "Unsupported file type"; 52428801 bytes → "File is larger than 50 MB"; exactly 52428800 → null.
- [ ] **Step 2–4:** run → FAIL, implement, run → PASS.

### Task 4 (frontend WebUpload/003): `/upload` page, cards, polling

**Files:**
- Create: `components/upload/upload-report.tsx`, `components/upload/check-list.tsx`, `components/upload/upload.module.css`, `components/upload/upload-report.test.tsx`
- Create: `app/upload/page.tsx` (same shape as `app/drive/page.tsx`, `active="upload"`, title "Upload documents")
- Modify: `components/app-shell.tsx` nav: add `{ key: "upload", href: "/upload", label: "Upload" }` after Drive

**Interfaces:**
- Consumes: `precheck`, `ACCEPT` (Task 3); `/api/documents` POST and `/api/documents/{id}` GET (Task 2); `useSession()` → `{ user, authFetch }`.
- Produces: `UploadReport` component; `CheckList({ checks }: { checks: CheckResult[] })` with labels Malware scan / Parsing / Prompt injection / PII and result labels passed / issue found / not run / pending / failed.

- [ ] **Step 1: Failing tests** (Vitest + Testing Library, fake timers, mocked `authFetch`):
  - non-Admin → "Admins only", no file input
  - `.exe` selected → card shows precheck message, `authFetch` not called
  - `shows backend upload error`: POST returns 415 `{"detail":"Unsupported file type"}` → card shows "Unsupported file type"
  - 202 → GET polled; first response all `pending`, second has injection `issue_found` "Rule jailbreak matched; awaiting Admin decision" → after 3 s card shows that text; when no `pending` remains, no further GET after another 3 s
  - two files → two cards, two POSTs
  - after 10 min of `pending` → "Still processing; check later", polling stops
  - unmount during polling → no GET after unmount
- [ ] **Step 2: Run** `npm test -- components/upload` → FAIL.
- [ ] **Step 3: Implement** components and page; each file posted as `FormData` with field `file`; poll with `setTimeout` chain cleared on unmount.
- [ ] **Step 4: Run** tests → PASS; `make verify` in RAG_FRONTEND (prettier, lint, tsc, tests, build).
- [ ] **Step 5: Records:** Evaluator over Tasks 2–4 (batch), fill WebUpload Evidence, TECHNICAL_DEBT/LEARNINGS in RAG_FRONTEND as needed; manual check: upload `samples/pii-sample.md` on the running stack and see PII `issue found`. Ask owner, then commit `feat(upload): add upload page with check report (WebUpload/001-003)`.
