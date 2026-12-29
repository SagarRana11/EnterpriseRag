# Plan: PII policies and review (PII)

## Technical approach
- **Build behind a switch.** Everything merges with `PII_REVIEW_ENABLED` off, so ingestion keeps working until the pages exist.
- **Split finding from masking first**, with today's output as the regression test (AC-PII-04). Policies are then added on a base known to be equal.
- **The engine is pure**: detections, labels, policies, corrections and exceptions in, actions out. The same function gives the preview, the released text and the outdated check.
- **One result per revision.** Every change makes revision n+1; approval names it, release writes it.
- **Large data stays out of Postgres.** Text and positions live in the encrypted review copy; Postgres holds groups, counts and decisions.

## Affected modules
| Module | Change |
|---|---|
| privacy (new) | `policy.py` engine, `transform.py`, `classify.py`, `reviews.py` states, service, schemas, repository, api, jobs |
| core/guardrails | `pii.py`: `detect()` beside `redact_texts()`; reversible identifiers; approved-value check |
| core | `encryption.py`: chunked AES-GCM from `cryptography`; settings |
| ingestion | `awaiting_review`, category, `uploaded_by`, sanitized title, encrypting object store, quarantine release, re-evaluation as a new version |
| access | new permissions in `policy.csv`; "who else could decide" for BR-PII-04 |
| retrieval, agent, guardrails, conversation, evaluation, graphrag | approved-value rule in place of plain redaction |
| main, worker | wiring, jobs, sweep, start-up check |

## Architecture changes (ADR links)
[ADR-0013](../../../docs/adr/0013-privacy-module-and-approved-values.md), Accepted (D-0219).

Seams: ingestion defines `ReviewGate.open(version, parsed)` and privacy implements it; privacy defines `VersionRelease.release/reject` and ingestion implements it; `main.py` and `worker.py` connect them (MD-4, MD-5).

## Database changes
Additive migrations, numbered at build time (0018 is the last; spec 022 also adds some).
1. `document_versions`: status value `awaiting_review`, `uploaded_by` (filled from `documents.created_by`), `reviewed`. `documents`: `category_id`, `alias_code`; existing ones get General. `gdrive_folders`: `category_id`.
2. New: `pii_categories`, `pii_policies` (level, category, version, rules), `pii_reviews`, `pii_groups` (type, label, action, level, counts), `pii_requests`, `pii_audit`. All carry `tenant_id`; the platform policy is the one row set without an organisation.

A new enum value cannot be removed by a downgrade: the downgrade is refused while a version is `awaiting_review`.

## API / contract changes
- `POST /documents` and the Drive folder routes: new field `category`. While the switch is off it is optional and defaults to General, so the current frontend keeps working.
- `VersionOut`: status `awaiting_review` and a review summary; the check `pii` is `pending` until release.
- New under `/privacy`: `reviews` (list, detail, elements, groups, corrections, marks, category, requests, decide, approve, reject, bulk-approve), `policies`, `categories`, `overview`, `audit`, `re-evaluations`.
- Run `frontend-sync` after the backend commits.

## Integration points
Ingest job, stale sweep, index notifier, quarantine and retry routes, department purge, Drive sync, backup (keys apart from data), Langfuse content tracing (dev only, D-0094).

## Implementation sequence
001–002 base (B1), 003–005 policies and classification (B2), 006–008 review and release (B3), 009–011 decisions, queue, existing documents (B4), 012–013 kept values (B5), 014–015 dashboard API and proof (B6).

## Testing strategy
- Unit: engine as a table of cases; review states as pure transitions (MD-11); transformations; identifiers split over stream pieces.
- Regression: outputs of the current redactor recorded before the split.
- Integration on real Postgres, MinIO, Qdrant and Neo4j: upload to answer; worker killed in each step; two documents with marker names, one kept and one masked.
- LLM: fake for behaviour, recording every request to prove AC-PII-06 and AC-PII-20; local Ollama for the live run; a labelled synthetic set for NFR-PII-05.

## Risks and trade-offs
- **Approval fatigue**: uncertain items first, bulk approval only without open requests, correction share on the dashboard.
- **Many admin decisions at first**: with `PII_LLM_TRUSTED` off every LLM label needs an admin when it matters. Accepted until accuracy is measured; default policies do not depend on labels, so they cause none.
- **Chat history now contains kept values.** Conversations are kept as today; someone who loses access to a document can still read their old answers.
- **Matching approved values** by text can miss another spelling; the value is then masked, which is the safe side.
- **Encrypted originals**: a lost key loses the files. The key step comes first in the getting-started guide, and backups are tested with it.
- **Switching off again** leaves waiting documents waiting; they can still be approved.
