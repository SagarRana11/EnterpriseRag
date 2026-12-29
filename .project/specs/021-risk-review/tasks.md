# Tasks: Review of the injection-risk flag (RRV)

Status: Approved (D-0185).

Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked (give reason).

- [~] RiskReview/assessor/001 Report incomplete assessments and prefer the judge's reason
  - Covers: FR-RRV-04, FR-RRV-06, AC-RRV-03
  - Depends on: -
  - Batch: B1
  - Seams: `InjectionRiskAssessor.assess` with a fake LLM and scorer
  - Output: core/guardrails/risk.py, tests
  - Verify: make verify
  - Evidence: 2026-12-27. test_core_guardrails_risk.py (AC-RRV-03); make check-backend 1337 passed. Evaluator PASS 2026-12-27 (5 minors, all fixed afterwards).
- [~] RiskReview/storage/002 Store the marker and show it in the version and the check report
  - Covers: FR-RRV-05, FR-RRV-07, FR-RRV-09, AC-RRV-04, AC-RRV-06
  - Depends on: RiskReview/assessor/001
  - Batch: B1
  - Seams: `compute_checks`; migration on real Postgres
  - Output: migration, ingestion/{models,schemas,checks,scanners,pipeline,service}.py, tests
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-27. test_ingestion_checks.py (AC-RRV-04), test_migrations_live.py (AC-RRV-06), test_ingestion_pipeline_live.py (AC-RRV-05, new assessment); full integration run on throwaway stores 178 passed, 1 skipped, before the Evaluator fixes; the changed files passed again after them. Evaluator PASS 2026-12-27 (5 minors, all fixed afterwards).
- [~] RiskReview/mark-safe/003 Mark a suspicious version safe
  - Covers: FR-RRV-01, FR-RRV-02, FR-RRV-03, FR-RRV-08, NFR-RRV-01, BR-RRV-01, BR-RRV-02, AC-RRV-01, AC-RRV-02, AC-RRV-05
  - Depends on: RiskReview/storage/002
  - Batch: B1
  - Seams: the HTTP route on real Postgres
  - Output: ingestion/{api,service}.py, tests
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-27. test_guardrails_events_live.py (AC-RRV-01, 02, 05, six requests at once, audit event), test_ingestion_api.py (403 and 404 on every route). Evaluator PASS 2026-12-27 (5 minors, all fixed afterwards).
