# HLD: PII policies and review

Status: confirmed by the owner (D-0218). Decisions: [D-0217, D-0218, D-0219](../../decisions.md). Details: [spec](spec.md), [plan](plan.md), [tasks](tasks.md).

Diagram: [hld.html](hld.html)

## Concept
Today one fixed rule set masks personal data, and a clean document is indexed without anyone looking at it. With this feature, three levels of policy decide what happens to each piece of personal data, the uploader sees the result before it counts, and only approved text reaches the index.

Two ideas carry the design:
- **Finding is separate from deciding.** Detection says "this is a phone number", classification says "of an employee", the policy says "show the last four digits". Each can change without the others.
- **Approval is for one exact result.** The text the uploader approved is, unchanged, the text that is indexed.

## Main flow
1. **Upload** with a document category. A Drive folder has a default category for its files.
2. **Malware scan, parsing, picture description, injection scan**: as today.
3. **Detection**: Presidio, the name model and the Indian recognizers, as today, but they now report what they found and where instead of masking at once.
4. **Context classification**: rules first, then the LLM for unclear cases.
5. **Policy engine**: gives every detection an action.
6. **Review**: the version waits in the new status `awaiting_review`. The uploader checks, corrects and approves; open requests are decided by an admin first.
7. **Release**: the sanitized text is written, the version becomes `ready`, and chunking, tables and graph start as today.

A version quarantined for prompt injection goes to review after an admin releases it. Today that release makes it `ready` directly. Its parsed text is kept in the encrypted review copy meanwhile; classification waits for the release, so the LLM never gets a document rated malicious. Rejecting it deletes the copy.

## Policies
| Level | Set by | What it can do |
|---|---|---|
| 1. Platform | Platform admin | Default action per type; locks types |
| 2. Organisation | Organisation admin | Change unlocked types; make locked types stricter only |
| 3. Document | Organisation admin, one per category | Same limits as level 2; the uploader's category selects it |

- **Actions**, from open to strict: keep, partial (`XXXXXX1234`), alias (`PERSON_1-A7F3`: the same value has the same alias within one document, the code belongs to the document), full tag (`<PERSON>`).
- **A rule** is: type + context label (or any) → action. The most specific level that has a rule wins; then the platform lock is applied and can only make the result stricter.
- **Locked at the start** (at least partial): Aadhaar, PAN, other national IDs, card numbers, bank accounts and IBAN, UPI IDs, medical licence. Names, emails, phones, IFSC and IP addresses are masked by default and can be changed. Dates, places and the other types kept by D-0052 stay as text.
- **Categories** at the start: HR, Customer/KYC, Contract, Financial, Policy/Public, General. Organisation admins can add, rename and disable them. General has no rules of its own.
- **Versions**: a saved policy is never edited; a change makes a new version. Each review records the versions it used.

Until spec 022 is built there is one organisation, and the current admin edits both the platform and the organisation level.

## Classification output
Each detection gets: type, context label (not to be confused with the existing document classification, public to confidential), confidence, short reason, action, and the policy level that decided.

- **Labels**: employee, customer, business contact, public figure or official, sample data, unknown.
- **Rules** use the category, headings, column names and nearby words. In a table the whole column is classified once, not each cell: one of our HR registers has about 116,000 cells.
- **LLM**: receives the text around an unclear detection with temporary identifiers (`[PERSON_1]`) instead of the values. The list that links identifiers to values stays on the platform.
- **Unknown, low confidence or LLM failure** goes to manual review, but only when the label would change the action. If every label leads to the same mask, nobody is asked.

## Review and approval
- **View**: the parsed text and tables with each detection highlighted, the original beside its replacement, and a list to filter. Equal detections are grouped, so one correction covers all of them.
- **Uploader can**: change the category, mark a detection as wrong, mark missed personal data, correct a label, request an exception, request manual review, approve or reject.
- **Corrections** apply at once and are logged. One that would unmask a locked type waits for a Dept Admin.
- **Exceptions**: decided by a Dept Admin, with a reason, for one version. Never for a locked type.
- **Which Dept Admin**: as for documents today, one who administers every department the document belongs to; otherwise the organisation admin.
- **Title and file name** are checked and reviewed like the text. Documents, answers and citations show the sanitized title.
- **An admin decides first** when there is an exception request, a manual review request or an uncertain detection, also one the uploader has corrected. The uploader then approves the final text.
- **Second person**: nobody decides their own exception or locked-type correction, unless they are the organisation's only admin; the audit log then says so.
- **Unreviewed**: never indexed. Overdue after 7 days, when a Dept Admin can take over. The previous approved version stays searchable.
- **Drive files** wait in a queue for the person who connected the folder or a Dept Admin, who can approve several together.
- **Policy changed while waiting**: the document is evaluated again and the reviewer sees the new result. An approval of the old result is refused.

## Dashboard for organisation admins
| Part | Shows |
|---|---|
| Policy editor | Action per type and label, for the organisation and each category; locked types visible, not editable; a warning when a cloud provider is active, because kept values are sent to it |
| Review and exceptions | Waiting documents with age and owner; approve, reject, bulk approve |
| PII overview | Counts by type, category and department; share of detections marked wrong; documents marked outdated |
| Audit log | Who approved, corrected, excepted or changed a policy, and when |

The overview and the audit log never show values. The pages get their own spec in the frontend repo; this spec provides the API.

## Kept values in search and chat
Today personal data is masked again before Cohere, before a cloud LLM and in the answer. A name that a policy keeps would still come out as `<PERSON>`, so these three steps change:

- **A value found in the passages retrieved for this question is approved**, because only approved text is indexed and search returns only what the user may read. This holds for documents released through review; older documents and their titles, which were never checked, keep today's masking. It is sent to the provider and shown in the answer. No list of approved values is needed.
- **Any other value in a question** is sent as a temporary identifier and put back on our side. Search itself runs on the original question, as today.
- **Any other value in an answer** is masked, as today.
- Table and graph results are built from approved text and follow the same rule.
- If this check fails, nothing is sent or shown, as today.

This replaces parts of BR-AGT-06 and FR-RET-11: approved personal data leaves the platform when a cloud provider is configured.

## Module changes
| Module | Change |
|---|---|
| **privacy** (new) | Owns policies, categories, classification, reviews, exceptions and the PII audit log. Review states change only here. |
| core/guardrails | Detection returns positions and types; applying an action is a separate step. The text redactor for chat stays and learns which values are approved. |
| ingestion | Status `awaiting_review`; category on documents and Drive folders; the uploader stored on each version (today only the document has a creator); sanitized title; hands parsed text to privacy and releases the version after approval. Quarantine release leads to review. |
| access | New permissions: review own upload, decide for a department, edit policies. |
| retrieval, agent, guardrails, conversation, evaluation, graphrag | Use the approved-value rule above. |
| chunking, tables | No change: they read the sanitized text. |

**Seams** (C-ARCH-1, MD-4, MD-5): ingestion defines a port "open a review for this version", implemented by privacy. Privacy defines a port "release or reject this version", implemented by ingestion. The composition roots connect them, so neither module imports the other's internals. The context classifier uses the existing LLM port.

**Jobs**: evaluation runs in the ingest job, before the wait. Release, re-evaluation and bulk approval run as worker jobs. A sweep marks overdue reviews and restarts a release that was lost.

## Data
| Data | Where | Personal data |
|---|---|---|
| Original file | MinIO, encrypted by the app; existing files by a one-time job | Yes |
| Review copy: unredacted parsed text with detections | MinIO, encrypted by the app | Yes |
| Sanitized text (`parsed.json`) | MinIO, written only at release | Only kept values |
| Policies, categories, reviews, decisions, audit log | Postgres | No: types, counts, group ids, user ids |

- **Encryption**: with the `cryptography` package already in use, and a new required key. Losing the key loses originals and review copies, not the index.
- **Access to the review copy**: the uploader and deciding admins until approval; after that Dept Admins of the department and organisation admins. Each view is logged. It is deleted with its version or document.
- **Free-text reasons** are masked before they are stored.

## Existing documents
They stay searchable and are marked "outdated policy", as are approved documents after a policy change. An admin starts the re-evaluation for chosen documents. Each one becomes a new version of the same file, so approved versions are never overwritten (BR-ING-02) and the indexers, which skip a version they already know, pick it up unchanged. The live version stays searchable until the new one is approved. Documents with a review copy skip parsing; older ones are parsed once more.

## Alternatives rejected
- **Strictest level always wins** or **most specific level wins**: the first makes category rules useless, the second makes platform rules guarantee nothing.
- **Everything inside ingestion**: already the largest module, and policies have their own life.
- **Mask first, unmask on request**: the reviewer could not see what was masked.
- **Reversible tokens in the index**: need a vault, key rotation and access rules for each value.
- **A stored list of approved values for chat**: a second copy of personal data to protect and keep current.

## Not in this spec
Redacted copies in the original format, the original page beside the text, custom context labels, category suggestions, email notices, new detectable types.

## Risks
- **Missed personal data**: what detection does not find is neither shown nor masked, and can reach a cloud LLM during classification. The uploader's review is the only later check. Known limits: TD-0059.
- **Review becomes a habit**: people may approve without reading. Uncertain items are listed first; the share of corrected detections shows whether reviews happen.
- **More personal data at rest**: the review copy is new and is kept.
- **Exceptions end with the version**: a re-evaluated document needs them again; the review shows the earlier ones.
- **Aliases weaken search**: a question with the real name does not find text that says `PERSON_1-A7F3`.
- **Wrong labels unmask data**: a customer labelled as employee gets the employee rule. Accuracy must be measured on a labelled set before the LLM may decide without review.
- **Large files**: masking the HR register took 111 s and the job limit is 15 minutes. Classification needs a cap on LLM calls; the rest goes to manual review.

## Answered by the owner (D-0218)
1. **Original files** are encrypted too, including existing ones.
2. **Aliases** carry a document code, such as `PERSON_1-A7F3`.
3. **An uncertain detection** corrected by the uploader still needs an admin.
