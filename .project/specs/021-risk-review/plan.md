# Plan: Review of the injection-risk flag (RRV)

Status: Approved (D-0185)

## Technical approach
Record the review next to the finding and never overwrite the finding. The assessor reports whether its Suspicious level rests on unchecked sections only.

## Affected modules
- `app/core/guardrails/risk.py`: mark each result as judged or not; sort by level, then judged first; add `incomplete` to the assessment.
- `app/modules/ingestion/scanners.py`, `pipeline.py`: carry and store the marker; clear the review fields on a new assessment.
- `app/modules/ingestion/service.py`, `api.py`: `mark_safe` beside `quarantine_suspicious`, with the same locking and errors.
- `app/modules/ingestion/checks.py`, `schemas.py`: new check state and `VersionOut` fields.

## Architecture changes (ADR links)
None.

## Database changes
Next free migration, on `document_versions`: `injection_incomplete` boolean not null default false; `injection_reviewed_at` timestamptz null; `injection_reviewed_by` uuid null. No backfill.

## API / contract changes
- New route `mark-safe`.
- `VersionOut`: two added fields. `CheckState`: added value `incomplete`; old frontends do not know it, so the frontend is released first.

## Integration points
Frontend spec 014-risk-review. No change for chunking, tables, graph or retrieval.

## Implementation sequence
001 assessor, 002 storage and check report, 003 action.

## Testing strategy
Unit tests with a fake LLM for the assessor and the report; integration tests on throwaway stores for the action and the migration.

## Risks and trade-offs
- A manager can clear a real attack. The finding and the audit event stay, and quarantine still works afterwards.
- "Not fully checked" will be common until the classifier thresholds are measured on bank documents. This spec makes the label honest; it does not reduce the number of flags.
