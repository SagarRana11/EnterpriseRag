# Progress

## Current state
Phase: Phase 1 closed 2026-12-29 with leftovers (D-0193); Phase 2 (hosted platform for many organizations, D-0198) in planning
Active spec: [023 PII policies and review](specs/023-pii-policies/spec.md) (Approved, D-0219)
Active milestone: none; the leftovers are in the [roadmap](roadmap.md#phase-1-leftovers-d-0193)
Active task: none; all tasks of spec 023 are built and wait for the owner (commit, agent decisions D-0220 to D-0225). Other tasks still marked `[~]` or `[ ]` are Phase 1 leftovers
Blockers: none.
Open decisions: /health per-dependency timeout (2 s default, TBD); graph extraction approach (ADR-0003); citation visibility (D-0006); BM25 index persistence; RRF/fusion parameters; GCP services (Phase 5, D-0032); cache threshold/TTL/vector mechanism (Phase 5, D-0018, D-0032); Qdrant isolation at many organizations (HLD 022 proposes keeping ADR-0009 for now); compliance
Next action: owner confirms the agent decisions of [spec 023](specs/023-pii-policies/tasks.md) and commits; then migration 0019, restart of API and worker. Owner reviews the Draft frontend spec 017 (frontend repo); `PII_REVIEW_ENABLED` stays off until its pages exist. Also open: owner reviews [spec 022](specs/022-organizations/spec.md) (Draft) and [ADR-0012](../docs/adr/0012-row-level-security-per-organization.md) (Proposed).

## Session log (newest first, keep last 5)
### 2026-12-30 (session 38, PII policies built)
Done: spec 023 tasks 002 to 015: policies on three levels, encrypted originals and review copies, context labels, review with corrections, marks, requests and approval before indexing, re-evaluation, approved values in search and answers, overview and audit log. Three Evaluator rounds. Two libraries logged chat messages and file names; stopped (D-0222), old logs still hold them. Not committed. Open: see Next action; restore of encrypted backups (TD-0090).
Tests run: see the Evidence of task 015.
Files modified: backend/app/modules/privacy (new), ingestion, agent, retrieval, guardrails, access, auth, core; alembic 0019; tests; docs; frontend repo: Draft spec 017
### 2026-12-29 (session 37, PII policies planning)
Done: interview, HLD 023 with diagram (confirmed, D-0217, D-0218), spec 023 with plan and 15 tasks Approved and ADR-0013 Accepted (D-0219), including marks for missed personal data. Task 001 built: detection reports positions, masking is a separate step, output unchanged. Planning committed (8e4d896), task 001 not committed. Open: frontend spec for the review and dashboard pages.
Tests run: see the Evidence of the task; make verify-integration not run.
Files modified: backend/app/core/guardrails/pii.py, tests, .project/{decisions,progress,LEARNINGS}.md, specs/023-pii-policies, docs/adr/0013
### 2026-12-29 (session 36, heading numbers and table captions)
Done: numbered headings nest by their number, and a table caption comes before its table (D-0211, spec 003 task 019 [~]). PY-STD-021 loses 3 partial SQL tables, accepted by the owner (TD-0088). Not committed. Open: restart the worker, then ingest documents again when the owner says so; owner confirms the agent decisions; Evaluator.
Tests run: see the Evidence of the task.
Files modified: backend/app/modules/ingestion/parsing.py, backend/tests/unit/test_ingestion_outline.py, .project/{decisions,progress,LEARNINGS,TECHNICAL_DEBT}.md, specs/003
### 2026-12-29 (session 35, wrong person masking)
Done: person names in documents are found by a stronger local model, so headings such as "Contacts by location" stay; chat, search, graph and evaluation use it too (D-0209, D-0210, spec 003 task 018 [~]). The spaCy model is removed (D-0212). Existing indexes kept on owner instruction. Not committed. Open: restart the worker and the API; owner confirms the agent decisions; Evaluator; memory in containers and masking time for cloud prompts (TD-0087).
Tests run: see the Evidence of the task; make verify-integration not run in full.
Files modified: backend/app/core/guardrails/{names,pii}.py, backend/app/{main,worker}.py, backend/app/modules/ingestion/jobs.py, backend/Dockerfile, tests, docs/getting-started.md, .project/{decisions,progress,LEARNINGS,TECHNICAL_DEBT}.md, specs/003
### 2026-12-29 (session 34, checks one by one)
Done: the running ingestion step is stored and the upload checks advance one by one (D-0207, spec 003 task 017 [~]; frontend D-0208). Migration 0018 applied locally. Not committed. Open: restart the worker, look at a real import in the browser, owner confirms the agent decisions, Evaluator.
Tests run: see the Evidence of the task; frontend checks and build pass, 397 tests.
Files modified: backend/app/modules/ingestion/{checks,models,pipeline,scanners,schemas,service}.py, alembic 0018, tests, .project/{decisions,progress}.md, specs/003, specs/022 plan (migration number); frontend repo
