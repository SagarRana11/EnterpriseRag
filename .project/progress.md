# Progress

## Current state
Phase: Phase 1 closed 2026-12-29 with leftovers (D-0193); Phase 2 (hosted platform for many organizations, D-0198) in planning
Active spec: [023 PII policies and review](specs/023-pii-policies/spec.md) (Approved, D-0219)
Active milestone: none; the leftovers are in the [roadmap](roadmap.md#phase-1-leftovers-d-0193)
Active task: PiiPolicies/detect-split/001 [~], waits for the batch B1 checks; other tasks still marked `[~]` or `[ ]` are Phase 1 leftovers
Blockers: none.
Open decisions: /health per-dependency timeout (2 s default, TBD); graph extraction approach (ADR-0003); citation visibility (D-0006); BM25 index persistence; RRF/fusion parameters; GCP services (Phase 5, D-0032); cache threshold/TTL/vector mechanism (Phase 5, D-0018, D-0032); Qdrant isolation at many organizations (HLD 022 proposes keeping ADR-0009 for now); compliance
Next action: PiiPolicies/encryption/002 of [spec 023](specs/023-pii-policies/tasks.md), then make verify-integration and the Evaluator for batch B1; write the frontend spec for the review and dashboard pages. Also open: owner reviews [spec 022](specs/022-organizations/spec.md) (Draft) and [ADR-0012](../docs/adr/0012-row-level-security-per-organization.md) (Proposed); after approval, start batch B1.

## Session log (newest first, keep last 5)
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
### 2026-12-29 (session 33, tables with drawn borders)
Done: fully bordered PDF tables are read from their borders, and Indian place names are no longer redacted as persons (D-0201). Table 3 of HR-CMP-007 matches the PDF in every cell. Not committed. Open: restart the worker and re-ingest affected PDFs; owner confirms the agent decisions; Evaluator; retrieval not measured.
Tests run: every part of make verify passes (run side by side; unit 1410, frontend 388); test_ingestion_parsing_live 2 passed; make verify-integration not run in full.
Files modified: backend/app/modules/ingestion/{ruled_tables,parsing}.py, backend/app/core/guardrails/pii.py, tests, .project/{decisions,progress,LEARNINGS}.md
### 2026-12-29 (session 32, HR test documents)
Done: 8 synthetic HR documents (1.1 to 4.7 MB; pdf, docx, xlsx, pptx, html) in docs/hr and in the owner's Google Drive, folder "Meridora HR (RAG test documents)"; answer key with 30 questions in docs/evaluation/hr/README.md (do not ingest it). Not indexed, on owner instruction. Not committed. Open: owner imports them; parsing and retrieval not measured.
Tests run: all files pass validate_upload; make check-docs. No code changed.
Files modified: docs/hr/, docs/evaluation/hr/README.md, .project/progress.md
### 2026-12-29 (session 32, Phase 2 planning)
Done: Phase 2 redefined as one hosted platform for many organizations (D-0198, roadmap); HLD 022 confirmed (D-0199); spec 022, plan and 13 tasks written as Draft, ADR-0012 Proposed. No code changed. Not committed. Open: owner approves the spec and the ADR; frontend spec for the new pages.
Tests run: make check-docs passes; make verify not run, only documents changed.
Files modified: .project/{decisions,progress,roadmap}.md, specs/022-organizations, docs/adr/0012
### 2026-12-29 (session 31, Drive import progress)
Done: picked Drive files report their state and reason (D-0196, spec 003 task 016 [~]); the Drive page shows them with the Upload card (frontend D-0197). Not committed. Open: why the owner's first import made no document is not known yet (worker log line `gdrive_import_completed` or `gdrive_import_failed`); restart the worker and import again; Evaluator, browser check.
Tests run: see the Evidence of the task; make verify-integration not run.
Files modified: backend/app/modules/ingestion/{imports,connectors,jobs,api,schemas}.py, tests, .project/{decisions,progress}.md, specs/003; frontend repo
### 2026-12-29 (session 30, chat and search for department members)
Done: Dept Admins can search the departments they administer (D-0194, spec 005 task 009 [~]); frontend shows the chat to every department member and the search to Dept Admins (frontend D-0195). Not committed. Open: owner confirms the agent decisions, browser check, Evaluator.
Tests run: make check-backend passes, unit 1381; test_retrieval_api_live 8 passed on throwaway stores; frontend checks and build pass, 362 tests; full make verify-integration not run.
Files modified: backend/app/modules/{access/service.py,retrieval/api.py}, tests, docs/getting-started.md, .project/{decisions,progress,LEARNINGS}.md, specs/005; frontend repo
### 2026-12-29 (session 29, Phase 1 closed)
Done: Phase 1 closed on owner instruction, leftovers listed in the roadmap (D-0193). No code, task marker or spec status changed. Not committed.
Tests run: make check-docs passes (trace, links, append-only); make verify not run, only documents changed.
Files modified: .project/{decisions,progress,roadmap}.md
