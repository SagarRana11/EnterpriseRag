# Plan: Retention, backups and chunking benchmark (OPS)

## Technical approach
- Retention: `conversation/retention.py` plans and runs (MD-8), `conversation/jobs.py` wraps it (MD-7). What evaluation keeps goes first, so a stop in between is finished by the next run.
- Backup: `scripts/backup.sh` in the pinned `postgres` image, so `pg_dump` matches the server. Database first, then files, so every document the dump names is in the archive.
- Restore: `scripts/restore.sh`. Qdrant and Neo4j are not backed up; clearing their state rows makes the existing sweeps rebuild them.
- Benchmark: chunks are built with the app's own chunker and searched in memory with the app's embedder and BM25 encoder.

## Affected modules
conversation, evaluation (service and repository), worker, config, Compose, Makefile.

## Architecture changes (ADR links)
None.

## Database changes
None.

## API / contract changes
None.

## Integration points
`evaluation.service.forget_messages`, wired in `worker.py`.

## Implementation sequence
001 to 003, independent of each other.

## Testing strategy
Retention on real Postgres; the backup by a drill into a throwaway database and MinIO.

## Risks and trade-offs
A backup is on the same disk as the data until the owner copies it elsewhere (TD-0076). Rebuilding the index takes as long as the first indexing.
