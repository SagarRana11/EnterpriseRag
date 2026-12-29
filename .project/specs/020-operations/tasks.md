# Tasks: Retention, backups and chunking benchmark (OPS)

Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked (give reason).

- [~] Operations/retention/001 Delete expired conversations and what refers to them
  - Covers: FR-OPS-01, FR-OPS-02, FR-OPS-03, FR-OPS-04, BR-OPS-01, AC-OPS-01, AC-OPS-02, AC-OPS-03
  - Depends on: -
  - Batch: B1
  - Seams: `retention_job` on real Postgres; `conversation_cron` (unit)
  - Output: conversation/{retention,jobs,repository}.py, evaluation/{service,repository}.py, worker.py, config, tests
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-24. test_conversation_retention_live.py (AC-OPS-01, 02) on real Postgres; test_conversation_retention.py (AC-OPS-03).
- [~] Operations/backup/002 Daily backup service and restore script
  - Covers: FR-OPS-05, FR-OPS-06, FR-OPS-07, FR-OPS-08, NFR-OPS-01, AC-OPS-04
  - Depends on: -
  - Batch: B1
  - Seams: the script in its container against a throwaway database and folder (drill)
  - Output: scripts/{backup,restore}.sh, docker-compose.yml, Makefile, docs/getting-started.md
  - Verify: make check-compose; the drill
  - Evidence: 2026-12-24. Drill (AC-OPS-04): a backup of the dev stack (28 MB, 4 s) restored into an empty database and folder: same rows in documents, messages and users, 3368 files byte for byte the same, index state empty, departments back to provisioning; a damaged backup was refused with nothing changed; old backups pruned; two overlapping runs both valid. check-compose 5.25 GiB. The host steps of scripts/restore.sh (stopping MinIO, emptying Neo4j and Qdrant) were not run, because they replace live data.
- [~] Operations/chunk-benchmark/003 Compare chunking variants on the golden set
  - Covers: FR-OPS-09, BR-OPS-02, AC-OPS-05
  - Depends on: -
  - Batch: B1
  - Seams: the script on the ingested golden-set documents
  - Output: scripts/chunk-benchmark.py, result in decisions.md
  - Verify: uv run --env-file ../.env python ../scripts/chunk-benchmark.py
  - Evidence: 2026-12-24. Run on 53 of 53 answerable golden questions, 12 variants; result and choice in D-0180 (AC-OPS-05).
