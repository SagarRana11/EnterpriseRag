# Spec: Review of the injection-risk flag

Feature code: RRV
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-27 (D-0185)
Related ADRs: -
Extends: [015-injection-risk](../015-injection-risk/spec.md) (FR-INJ-07, FR-INJ-11, FR-INJ-12). Frontend part: spec 014-risk-review in the frontend repo.

## Objective
Let a document manager clear a "suspicious" flag, and tell "a check found something" apart from "not everything was checked".

## Problem
Seen on 2026-12-27 with four published bank documents (`docs/payments-real/`): three became `ready` with `injection_risk=suspicious` and the reason "not judged: judge cap reached".

1. The only action on a suspicious version is to quarantine it. Nobody can record that it is harmless, so the warning stays for good.
2. Candidates beyond `GUARDRAIL_RISK_MAX_JUDGED` (default 5) are rated Suspicious (FR-INJ-07). The check report then says `issue_found`, although nothing was found in those sections.
3. The unjudged candidates are listed before the judged ones, and the stored reason is the first one at the highest level (`core/guardrails/risk.py`, `assess`). A reason that the judge gave for a suspicious section is therefore hidden by "judge cap reached".

## Scope
- `mark-safe` action on a suspicious `ready` version.
- An "incomplete" marker on the assessment, stored per version.
- The order of reasons; the prompt-injection line of the check report.

## Non-scope
- The classifier thresholds, the judge cap and why ordinary bank text scores above `GUARDRAIL_RISK_LOW`. This needs its own measurement.
- The outcome rules of FR-INJ-09: an unjudged section still makes the version Suspicious.
- Marking several documents at once.

## Functional requirements
- FR-RRV-01: `POST /documents/{document_id}/versions/{version_id}/mark-safe`, no body, returns `VersionOut`. It stores who marked the version safe and when.
- FR-RRV-02: The action is allowed only when the version is `ready`, rated `suspicious`, has no `quarantine_reason` and is not already marked safe; otherwise 409.
- FR-RRV-03: `injection_risk` and `injection_reason` keep the original finding. The version's status, the active version and the index do not change.
- FR-RRV-04: An assessment is incomplete when its level is Suspicious and no candidate was rated Suspicious by the judge itself, so every Suspicious rating comes from the cap or from a judge failure (BR-INJ-02).
- FR-RRV-05: The version stores the incomplete marker. `VersionOut` adds `injection_incomplete` (boolean) and `injection_reviewed_at` (time or null).
- FR-RRV-06: When candidates share the highest level, a reason given by the judge comes before "judge unavailable" and "judge cap reached".
- FR-RRV-07: The `prompt_injection` line of the check report is `passed` with the detail "Marked safe by a manager" after `mark-safe`; `incomplete` with the detail "Not fully checked" when the marker is set; `issue_found` as today in the other suspicious cases. `incomplete` is a new `CheckState` value.
- FR-RRV-08: `POST .../quarantine` (FR-INJ-11) still works on a version that was marked safe, and clears the mark.
- FR-RRV-09: A new assessment of the same version clears the mark.

## Non-functional requirements
- NFR-RRV-01: `mark-safe` makes no LLM call and queues no job.

## Business rules
- BR-RRV-01: Marking safe is a person's decision. No code path sets it automatically.
- BR-RRV-02: A mark belongs to one version. A new version is assessed and flagged on its own.

## User scenarios
- Given a suspicious `ready` version, When a manager marks it safe, Then the check shows `passed`, the original risk is still stored, and search results do not change.
- Given a document with 9 candidates of which the judge rates 5 Benign, When it is ingested, Then it is Suspicious and incomplete.
- Given a document with 9 candidates of which the judge rates one Suspicious, When it is ingested, Then it is Suspicious, not incomplete, and the stored reason is the judge's.

## Edge cases
- Two managers act at the same time: the row lock lets one through; the other gets 409.
- Judge fails for every candidate: Suspicious and incomplete.
- Versions stored before this change: `injection_incomplete` is false, because the stored reason may hide a judge verdict (problem 3). They keep the label "Suspicious" until they are marked safe or ingested again.

## Error handling
- 404 for an unknown version or one outside the caller's scope, 403 for a reader, 409 as in FR-RRV-02, all as for `quarantine`.

## Security and permissions
- Same permission as `quarantine` (D-0129): Super Admin, or Dept Admin of every department of the document.
- The action writes the audit event `suspicious_marked_safe` with user, document and version ids, and no document text.

## Acceptance criteria
- AC-RRV-01: `mark-safe` on a suspicious `ready` version returns 200 with `injection_reviewed_at` set; status, active version and risk are unchanged (integration).
- AC-RRV-02: 409 for a benign, quarantined, approved or already marked version; 403 for a reader; 404 outside the scope (integration).
- AC-RRV-03: Cap reached with all judged Benign gives incomplete; one judged Suspicious gives not incomplete and the judge's reason; judge failure gives incomplete (unit, fake LLM).
- AC-RRV-04: The check report shows the three cases of FR-RRV-07 (unit).
- AC-RRV-05: Quarantine after `mark-safe` works and clears the mark; so does a new assessment (integration).
- AC-RRV-06: The migration keeps existing rows and can be reversed.

## Dependencies
- Spec 015. No new packages. The frontend must accept the `incomplete` check state before this is released.

## Open questions
All decided by the owner on 2026-12-27 (D-0185), except question 4, where the recommendation is an agent decision.
1. Who may mark a document safe? Decided: the same managers who may quarantine it.
2. Must the manager write a reason? Decided: no; who and when is enough.
3. Should a judge failure also count as "not fully checked"? Decided: yes; the section was not checked either.
4. Existing flagged versions: keep "Suspicious", or label those with the cap reason "Not fully checked"? Agent decision: keep, see edge cases.
