# Data models

Tables that are hard to read from the code alone. Other tables: see the `models.py` of each module.

## PII policies and review (spec 023, migration 0019)

| Table | Holds | Notes |
|---|---|---|
| `pii_categories` | Document categories of an organisation | Six start categories, made on first use. A document with no category belongs to General |
| `pii_policies` | One row per saved policy version | Never changed after saving. Level `platform` has no organisation; `category` has a category. Platform version 0 is in the code (`privacy/policy.py`) |
| `pii_reviews` | One review per document version | State, revision, the policy versions used, and corrections as places (`e12`, 40, 48), never as values |
| `pii_groups` | Counts per type, label and action of a review | For the dashboard; replaced at every change |
| `pii_requests` | Exceptions, manual reviews, corrections and uncertain detections waiting for an admin | Reasons are masked before they are saved |
| `pii_audit` | Who did what, and who looked at a review | Ids, types and counts only |

Columns added elsewhere: `document_versions.uploaded_by`, `.needs_review` (went through the review step) and `.reviewed` (released by it, so its text is approved); `documents.category_id` and `.alias_code`; `gdrive_folders.category_id`.

Files per version in the object store: the original and `review.bin` (unmasked text with its detections), both encrypted when `PII_DATA_KEYS` is set; `parsed.json` (the approved text), written only at release. Versions made by a re-evaluation share the original of the version they come from.
