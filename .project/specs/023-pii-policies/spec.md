# Spec: PII policies and review

Feature code: PII
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-29
Related ADRs: [ADR-0013](../../../docs/adr/0013-privacy-module-and-approved-values.md) (privacy module, approved values)
HLD: [hld.md](hld.md) · Diagram: [hld.html](hld.html) · Decisions: D-0217, D-0218, D-0219

## Objective
Three levels of policy decide what happens to personal data in a document, the uploader sees and approves the result, and only that approved text is indexed.

## Problem
One fixed rule set masks every document the same way (FR-ING-11). Nobody sees what was masked, wrong masking is found only through bad answers, organisations cannot set their own rules, and a clean document is indexed without anyone looking at it.

## Scope
- Platform, organisation and category policies, with locked types.
- Detection with positions, context labels, and a policy engine that gives each detection an action.
- Review by the uploader; decisions by an admin where needed; release to the index.
- API for the review screen and the admin dashboard.
- Encryption of original files and review copies.
- Approved kept values in search, chat and answers.
- Marking and re-evaluating documents indexed under older policies.

## Non-scope
- The pages themselves: a spec in the frontend repo.
- Redacted copies in the original format; the original page beside the text.
- Custom context labels, category suggestions, email notices, new detectable types.
- Separate platform and organisation admins: they arrive with spec 022. Until then the auth role `admin` holds both.

## Functional requirements
Policies
- FR-PII-01: A policy is a set of rules: entity type + context label (or any) → action. Actions, from open to strict: `keep`, `partial`, `alias`, `tag`. There is one platform policy, one per organisation, and one per category.
- FR-PII-02: For each detection the most specific level with a matching rule decides: category, then organisation, then platform. Within one level a rule for the label beats a rule for any label. The platform lock is applied last and can only make the action stricter.
- FR-PII-03: The platform policy has a rule for every detectable type and a minimum action for each locked type. Locked with minimum `partial` at the start: Aadhaar, PAN, other national and tax IDs, driving licence and passport numbers, card numbers, bank accounts and IBAN, UPI IDs, medical licence. Default action for every type: `tag`, as today. Types kept by D-0052 are not detected and have no rules.
- FR-PII-04: Saving a policy creates a new version; versions are never edited or deleted. Saving is refused for an unknown type or label, a rule weaker than the lock, and `partial` for a type without a partial format.
- FR-PII-05: Categories at the start: HR, Customer/KYC, Contract, Financial, Policy/Public, General. An organisation admin adds, renames and disables them. General has no rules and cannot be disabled. A disabled category cannot be chosen; documents keep it.

Transformations
- FR-PII-06: `partial` shows the last four characters of numbers with at least eight, the first letter and the domain of an email address, and the bank part of a UPI ID; a shorter value becomes a tag. Person names have no partial format.
- FR-PII-07: `alias` replaces a value with `TYPE_n-CODE`, such as `PERSON_1-A7F3`. Equal values, ignoring case and spacing, have the same alias within a document version. The code belongs to the document, is unique in the organisation and is at least four characters.

Detection and classification
- FR-PII-08: Detection reports type, position and score for the text, section headings, title and file name, with the filters used today (D-0138, D-0188, D-0201, D-0209). Tables are read cell by cell.
- FR-PII-09: Each detection gets a context label (`employee`, `customer`, `business_contact`, `public_figure`, `sample_data`, `unknown`), a confidence, a short reason, an action and the level that decided. Rules use the category, headings, column names and nearby words. A table column is classified once.
- FR-PII-10: Detections the rules leave unclear go to the configured LLM only when the label would change the action. Personal data in the text sent is replaced by temporary identifiers; the values stay on the platform. Calls per document are capped (`PII_LLM_MAX_CALLS`).
- FR-PII-11: A detection is uncertain when its label would change the action and the label is `unknown`, below `PII_LABEL_MIN_CONFIDENCE`, or not decided because of the cap or an LLM failure. Until `PII_LLM_TRUSTED` is on, a label from the LLM is a suggestion and also counts as uncertain. An uncertain detection is masked with the strictest action any label would give.

Review
- FR-PII-12: After parsing and the injection scan the version becomes `awaiting_review`. A quarantined version enters review when a manager releases it, not `ready`; detection and the LLM do not run before that.
- FR-PII-13: A review has one state: `evaluating`, `admin_decision`, `uploader_review`, `releasing`, `released` or `rejected`. Allowed: `evaluating`→`admin_decision` or `uploader_review`; `uploader_review`↔`admin_decision`; either →`evaluating` or `rejected`; `uploader_review`→`releasing`→`released`.
- FR-PII-14: The review shows the title and parsed text page by page, each detection with original value, replacement, label, confidence, reason and level, and a list filtered by type, label, action and uncertainty. Equal detections of one type and label form a group; uncertain groups come first.
- FR-PII-15: The uploader can, per group or single detection, mark it as wrong or change its label; change the category; request an exception with a reason; request a manual review with a note; approve; reject. Each change gives a new revision of the result.
- FR-PII-32: The uploader can select text in the review, also in the title, and mark it as personal data with a type. It applies at once to every equal occurrence in the document and is logged. The action comes from the policy for that type; where the policy says `keep`, the mark gives `tag`. A selection stays inside one table cell or paragraph. Whoever set a mark can remove it before approval. Re-evaluating the same file applies its marks again.
- FR-PII-16: A correction applies at once and is logged. A correction that would weaken the action of a locked type becomes a request.
- FR-PII-17: Open requests (exception, manual review, locked-type correction, uncertain detection) are decided by an admin before the uploader can approve. A corrected uncertain detection still needs the admin (D-0218).
- FR-PII-18: The final approval names the revision shown. An approval of another revision, or with an open request, gives 409.
- FR-PII-19: On approval a worker job writes the sanitized `parsed.json` and title of exactly that revision and makes the version `ready`; indexing then starts as today. If the file cannot be written, the version stays unreleased and the job is retried.
- FR-PII-20: Rejecting makes the version `rejected` and deletes its review copy; the original is kept (D-0050).
- FR-PII-21: Saving a policy evaluates waiting reviews it affects again. Corrections stay; an exception for a type that is now locked lapses.

Queue and dashboard
- FR-PII-22: Upload takes a category (required). A Drive folder has a default category; its files wait for the person who connected the Drive or a Dept Admin. A new version starts with the category of the document.
- FR-PII-23: Several reviews without open requests can be approved in one call, each with its revision; the answer reports each one.
- FR-PII-24: A review is overdue 7 days after it last became ready for someone (`PII_REVIEW_OVERDUE_DAYS`). A Dept Admin can then give the final approval in place of the uploader, and at any time when the uploader's account is disabled or no longer has access.
- FR-PII-25: The overview gives counts by type, category and department, the share of detections marked wrong, waiting and overdue reviews, and outdated documents. The audit log lists approvals, rejections, corrections, marks, requests and their decisions, policy and category changes, and views of review copies, with user, time and policy versions.

Existing documents
- FR-PII-26: An indexed document is outdated when it was never reviewed or a policy version used in its review has been replaced by one that changes a rule for a type found in it. Outdated documents stay searchable.
- FR-PII-27: An admin starts re-evaluation for chosen documents. Each becomes a new version of the same file and goes to review without a new scan or, when a review copy exists, a new parse. The active version stays searchable until the new one is released. Earlier exceptions are shown, not applied.

Kept values
- FR-PII-28: A value is approved for one question when it stands in a retrieved passage, table result or graph fact that comes from a version released through review. Approved values are sent to Cohere and the LLM and shown in answers unchanged.
- FR-PII-29: Other personal data in a question, the conversation or a title is replaced by a temporary identifier before it goes to a cloud provider and put back in what returns. An identifier that cannot be matched becomes a tag. Other personal data in an answer is masked, as today.

Storage and switch
- FR-PII-30: Original files and review copies are encrypted by the app with `PII_DATA_KEYS`: the first key encrypts, all listed keys decrypt. A worker job encrypts files stored before; it can be stopped and run again.
- FR-PII-31: `PII_REVIEW_ENABLED` (default off) turns the review step on. Off, ingestion works as today. On without `PII_DATA_KEYS`, the API and worker refuse to start.

For the review pages (added 2026-12-30, D-0227)
- FR-PII-33: A review names the people in it by email address: the uploader, who asked, decided, corrected or marked. Also of closed accounts, and only to someone who may see the review.
- FR-PII-34: A detection and a group name the last correction or mark behind them, also one that waits for an admin, so it can be taken back. A group whose places have different ones names none.
- FR-PII-35: Everyone signed in can ask whether the review step is on (`GET /privacy/settings`).
- FR-PII-36: A review says whether the caller opened its text at least once, so approving several can say how many were never opened (frontend D-0226).

## Non-functional requirements
- NFR-PII-01: Ingestion of the 116,000-cell HR register, up to its review, stays within the 15 minute job limit.
- NFR-PII-02: A page of the review loads in at most 2 s at p95 for that file.
- NFR-PII-03: The kept-value check adds at most 300 ms at p95 to a chat turn.
- NFR-PII-04: Personal data never appears in logs, metrics, job arguments, Redis, error messages, or the policy, review and audit tables. Free-text reasons are masked before storage. Group ids are plain numbers, not hashes of values.
- NFR-PII-05: On a labelled test set, a wrong label may weaken the action for at most 2% of detections before `PII_LLM_TRUSTED` may be turned on. The result is recorded per model.
- NFR-PII-06: Encrypting and decrypting a 50 MB file uses at most 16 MB of extra memory.

## Business rules
- BR-PII-01: No text is indexed from a version that needs review before its final approval.
- BR-PII-02: No policy, correction or exception weakens a locked type below its minimum. Only an admin's decision that a detection is wrong removes it.
- BR-PII-03: The indexed text is exactly the text of the approved revision.
- BR-PII-04: Nobody decides their own request. When no other active account could decide it, they may, and the audit log marks it `self_decided`.
- BR-PII-05: Requests are decided by a Dept Admin of every department the document belongs to, or an organisation admin.
- BR-PII-06: An exception covers one type and label in one document version, needs a reason, and is never possible for a locked type below its minimum.
- BR-PII-07: The review copy is open to the uploader until release and to the admins of BR-PII-05. Every view is logged. It is deleted when the version is rejected or the document deleted.
- BR-PII-08: Only organisation admins change organisation and category policies; only platform admins change the platform policy.
- BR-PII-09: If detection, the policy engine or the kept-value check fails, nothing is released, sent or shown.
- BR-PII-10: Values that link temporary identifiers to personal data never leave the platform and are not stored.

## User scenarios
Given an uploader and a contract, When they choose the category Contract and the checks finish, Then they see each detection with its replacement and nothing is searchable yet.
Given a heading masked as a person, When the uploader marks it as wrong, Then the preview shows the heading and the approved text contains it.
Given an HR policy that keeps employee names, When an approved HR document is asked about an employee, Then the answer shows the name, and a customer's name in the same document stays masked.
Given an uploader who wants employee phone numbers kept in one document, When they request an exception, Then a Dept Admin decides and only that version changes.
Given a Drive folder with 40 clean files, When they are synced, Then the person who connected it approves them together.
Given a stricter organisation policy, When it is saved, Then affected documents are marked outdated and stay searchable until re-evaluated versions are approved.

## Edge cases
- No personal data found: the review still needs approval (BR-PII-01).
- Overlapping detections: the longer one counts; for equal length the stricter action.
- One value found as two types: each occurrence follows its own type.
- "R. Kumar" and "Ravi Kumar" get different aliases.
- A newer version is approved before an older one: the older one is released but does not become active (FR-ING-04).
- A department is added while a document waits: the deciding admins follow the document's departments of that moment.
- The document is deleted during review: the review closes, its copy is deleted, and a running release stops.
- Two people approve at the same moment: the row is locked; the second gets 409.
- The LLM changes or drops a temporary identifier: that detection is uncertain.
- The review step is turned off while documents wait: they stay waiting and can still be approved.

## Error handling
- 403 without permission to review or decide; 404 for a document the user may not see; 409 for an old revision, an open request or a wrong state; 422 for an invalid policy.
- LLM failure: detections become uncertain, the review opens anyway. Detection failure: the ingestion retry rules apply (FR-ING-12), then `failed`.
- A review copy that cannot be decrypted: the review shows a safe error and can be evaluated again from the original.
- A lost release or evaluation job is queued again by the sweep.

## Security and permissions
- New permissions in the access policy: review own upload (contributor and above), decide for a department (Dept Admin), manage organisation policies and see the dashboard (`admin`), manage the platform policy (`admin` now; the platform flag of spec 022 later). This changes authorization policy (constitution, Approval boundaries): approval of this spec covers it.
- Approved personal data leaves the platform when a cloud LLM or Cohere is configured (D-0217). The policy API returns which cloud providers are active, so the editor can warn.
- Replaces, once `PII_REVIEW_ENABLED` is on: the "redacted always" part of BR-AGT-06 and FR-RET-11, and automatic activation after redaction (FR-ING-04, FR-ING-11).
- The key is never logged and must be backed up apart from the data. Losing it loses originals and review copies, not the index.

## Acceptance criteria
- AC-PII-01: Precedence, label rules and locks of FR-PII-02 hold for every combination of level, label and lock; a policy that weakens a lock is refused with 422.
- AC-PII-02: Editing a policy makes a new version, the old one can still be read, and a review names the versions it used.
- AC-PII-03: Each action gives the FR-PII-06 and FR-PII-07 output; equal values share an alias, two documents never share a code.
- AC-PII-04: With default policies the sanitized text of the redaction regression texts equals today's output.
- AC-PII-05: A table column gets one label; table rows and columns survive every action.
- AC-PII-06: No detected value is in any LLM request made for classification; the cap and an LLM failure lead to uncertain detections, not to a failed document.
- AC-PII-07: With the review on, an uploaded document has no chunk, table row or graph fact before approval and has them after it.
- AC-PII-08: The indexed text and title equal the approved revision; approving an older revision gives 409.
- AC-PII-09: Corrections change the preview at once; one on a locked type waits for an admin.
- AC-PII-10: With an open request the uploader's approval gives 409; the requester cannot decide it; a sole admin can, marked `self_decided`.
- AC-PII-11: An exception changes only its version, and is refused for a locked type.
- AC-PII-12: Quarantined → released by a manager → `awaiting_review`, with no LLM classification before the release; rejecting deletes the review copy.
- AC-PII-13: Drive files get the folder's category and wait; bulk approval reports success and conflict per document.
- AC-PII-14: After 7 days a review is overdue and a Dept Admin can approve it; before that they get 403, unless the uploader is disabled or lost access.
- AC-PII-15: A policy change re-evaluates waiting reviews and marks exactly the affected indexed documents as outdated.
- AC-PII-16: Re-evaluation creates a new version, the old text stays searchable until release, and after it search returns only the new text.
- AC-PII-17: Every state change of FR-PII-13 works and every other gives 409; killing the worker during evaluation or release loses nothing.
- AC-PII-18: Overview numbers match the stored reviews; the audit log has an entry for each action in FR-PII-25; neither contains a value.
- AC-PII-19: Each role gets 403 or 404 on routes it may not use; the uploader cannot open the review copy after release.
- AC-PII-20: A kept name appears in the answer and in the cloud request; a name from an unreviewed document and one typed only by the user are not in the cloud request in readable form, also when an identifier is split over streamed pieces.
- AC-PII-21: Stored originals and review copies are unreadable without the key; download, retry and parsing work; the encryption job can be interrupted and finishes; a second key can be added and the old one still decrypts.
- AC-PII-22: With `PII_REVIEW_ENABLED` off, the existing ingestion tests pass unchanged; on without a key, start-up fails with a clear message.
- AC-PII-23: A search of logs, metrics, Redis and the new tables after an end-to-end run finds none of the test document's personal data.
- AC-PII-25: A marked value is masked at every equal occurrence in the preview and the indexed text, also when the policy keeps its type and after re-evaluation of the same file; no admin is needed; removing the mark restores the earlier result.
- AC-PII-24: NFR-PII-01, NFR-PII-02, NFR-PII-03, NFR-PII-05 and NFR-PII-06 are measured and recorded.
- AC-PII-26: A review shows the addresses of its people and of nobody else; a closed account keeps its address; other tenants get nothing.
- AC-PII-27: Each changed place names its correction, before and after taking one back, and while an admin has not decided.
- AC-PII-28: Any signed-in user gets the state of the review step; without a token 401.
- AC-PII-29: Opening the text of one review marks that one, for that person only.

## Dependencies
- Specs 003, 004, 005, 008, 012, 013, 015, 018 and 019. ADR-0013 (Accepted, D-0219).
- No new package: `cryptography` is already used.
- Frontend: review and dashboard pages. `PII_REVIEW_ENABLED` stays off until they exist, because uploads would otherwise wait where nobody can approve them.
- Spec 022: whichever is built second adds its part: `tenant_id` policies for the new tables, and the platform flag for the platform policy.

## Open questions
- None. `PII_LABEL_MIN_CONFIDENCE` 0.7 and `PII_LLM_MAX_CALLS` 20 were kept after the measurement of task 005 (D-0221).
