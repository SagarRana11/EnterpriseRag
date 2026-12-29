# Spec: Retention, backups and chunking benchmark

Feature code: OPS
Status: Approved
Approved by: owner-delegated (D-0177)      Approved on: 2026-12-24
Related ADRs: -

## Objective
Finish roadmap step 17: delete old conversations, back up what cannot be rebuilt, and check by measurement that the chunking settings are the right ones.

## Problem
Conversations are kept for ever, although the overview promises 90 days. Nothing is backed up. Chunk size, overlap and structure rules were never compared with alternatives on one corpus (TD-0061).

## Scope
A retention job in the worker; a Compose service that backs up daily, with a restore script; a benchmark script and its result.

## Non-scope
Off-site or encrypted backups; point-in-time recovery; backup of Langfuse, metrics, Redis or `.env`; retention of documents, security events or Langfuse traces; changing the reranker or the context notes.

## Functional requirements
- FR-OPS-01: A conversation is deleted, with its messages, when its newest message (or, without messages, its creation) is more than `CONVERSATION_RETENTION_DAYS` (default 90) old. All tenants.
- FR-OPS-02: Ratings, online scores and pending or rejected feedback drafts about deleted messages are deleted too, through the evaluation module's interface. Approved drafts stay.
- FR-OPS-03: `CONVERSATION_RETENTION_DAYS=0` switches retention off.
- FR-OPS-04: Retention runs hourly in the worker, in batches, and logs counts only.
- FR-OPS-05: The Compose service `backup` writes one backup a day to `BACKUP_DIR`: a dump of the app's Postgres schema and an archive of the stored documents, with checksums. `make backup` makes one at once.
- FR-OPS-06: Finished backups older than `BACKUP_KEEP_DAYS` (default 7) are deleted, never the newest three. A backup's age is in its name.
- FR-OPS-07: Two backups at the same time do not disturb each other. A failed backup leaves no finished backup behind and is tried again after 10 minutes; the service is unhealthy when the newest backup is older than 26 hours.
- FR-OPS-08: `make restore STAMP=<name>` refuses while the API or the worker runs, asks for the backup's name, checks the checksums, replaces the database in one transaction, then the documents, and empties the search index and the graph, which the worker rebuilds.
- FR-OPS-09: `scripts/chunk-benchmark.py` compares chunking variants on the ingested golden-set documents and writes nothing to the app's stores.

## Non-functional requirements
- NFR-OPS-01: The core memory budget stays within 10 GiB (D-0044).

## Business rules
- BR-OPS-01: A conversation used again before its deletion is kept.
- BR-OPS-02: A chunking default changes only when a variant is clearly better on the golden set.

## User scenarios
Given a chat last used 91 days ago, When the worker's hourly job runs, Then the chat and its ratings are gone.
Given yesterday's backup and an empty disk, When the owner restores it, Then documents, users and chats are back and search works again once the worker has re-indexed.

## Edge cases
Worker stopped between the two deletes: the next run finishes. Laptop asleep at the planned hour: the backup runs when the service wakes. Backup damaged: restore stops before anything is replaced.

## Error handling
See FR-OPS-07 and FR-OPS-08. A database still in use makes the restore give up after 15 s.

## Security and permissions
Backups hold personal data and password hashes: files are readable by their owner only, and `backups/` is git-ignored. Retention has no route; only the worker runs it.

## Acceptance criteria
- AC-OPS-01: Expired conversations, their messages, ratings, scores and undecided drafts are gone; a conversation begun long ago but used recently, and approved drafts, stay (real Postgres).
- AC-OPS-02: A conversation that gets a message after the plan is kept (real Postgres).
- AC-OPS-03: Retention is on by default for 90 days and off with 0.
- AC-OPS-04: A backup restored into an empty database and folder gives the same rows and objects; a damaged one is refused and changes nothing; an old one is pruned.
- AC-OPS-05: The benchmark reports recall, MRR and tokens for each variant, and the chosen default is recorded in `decisions.md`.

## Dependencies
Specs 004, 008, 016, 017, 018.

## Open questions
- Where a second copy of the backups goes: TBD - Requires confirmation.
