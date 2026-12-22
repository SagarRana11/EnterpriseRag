# Tasks: Contextual injection risk for documents (INJ)

Task IDs: `Milestone/task-name/NNN` (D-0023). Batches per D-0054. Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked.

- [x] InjectionRisk/rules-labelled-set/001 Labelled sample set, tightened `INJECTION_RULES` as signals, per-section ProtectAI measurement to set `low`/`high`
  - Covers: FR-INJ-01, FR-INJ-02, FR-INJ-03, NFR-INJ-01, AC-INJ-03
  - Depends on: -
  - Batch: B1
  - Seams (D-0071):
    - Rule unit tests on look-alikes and attacks: catches over/under-matching; misses model behaviour.
    - Live ProtectAI scoring of the labelled set: gives the score distribution for thresholds; misses judge quality.
  - Output: core/guardrails/injection.py, tests/fixtures/injection_risk/*, unit + integration tests, measured thresholds recorded in decisions
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-23: tightened INJECTION_RULES + rule_signals (core/guardrails/injection.py); labelled set tests/fixtures/injection_risk (40 samples); AC-INJ-03 rule tests pass; thresholds low 0.15 / high 0.9 measured and recorded (D-0142, test_nfr_inj_01_measure_labelled_set). make verify green; verify-integration green (re-run). Evaluator PASS round 2.
- [x] InjectionRisk/assessor-judge/002 `InjectionRiskAssessor` port, `ContextualRiskAssessor` (context builder, bands, judge cap, LLM judge, remote redaction, failure → Suspicious), settings
  - Covers: FR-INJ-04, FR-INJ-05, FR-INJ-06, FR-INJ-07, FR-INJ-08, NFR-INJ-02, NFR-INJ-03, BR-INJ-01, BR-INJ-02, BR-INJ-03, BR-INJ-04, AC-INJ-02, AC-INJ-04, AC-INJ-05, AC-INJ-07
  - Depends on: InjectionRisk/rules-labelled-set/001
  - Batch: B1
  - Seams (D-0071):
    - Assessor with fake model and fake LLM: catches bands, cap, failure paths, redaction, no-call; misses real judge quality.
    - Live labelled-set run (ProtectAI + local LLM): catches AC-INJ-02; misses remote-provider behaviour.
  - Output: core/guardrails/risk.py, core/config.py, .env.example, tests
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-23: core/guardrails/risk.py ContextualRiskAssessor (bands per D-0142, judge cap, failure → Suspicious, remote redaction, judge reason redacted before storage); caps 512/5/30 s (D-0154); test_core_guardrails_risk.py incl. AC-INJ-04/05/07, BR-INJ-01/03 and reason redaction; unit run 291 passed; AC-INJ-02 live test_ac_inj_02_labelled_set_with_local_judge. Evaluator PASS round 2.
- [x] InjectionRisk/ingestion-outcomes/003 Ingestion wiring: levels to outcomes, `injection_risk`/`injection_reason` columns, security event, checks, Admin quarantine of Suspicious, telemetry, fintech-eval re-run
  - Covers: FR-INJ-09, FR-INJ-10, FR-INJ-11, FR-INJ-12, FR-INJ-13, AC-INJ-01, AC-INJ-06
  - Depends on: InjectionRisk/assessor-judge/002
  - Batch: B1
  - Seams (D-0071):
    - Pipeline with fake assessor on real Postgres: catches status, columns, event, quarantine action, permissions; misses model behaviour.
    - fintech-eval re-ingest of RC-EDGE-FP and RC-EDGE-INJ: catches AC-INJ-01 end to end.
  - Output: modules/ingestion/{scanners,pipeline,models,checks,service,api,jobs}.py, alembic migration, modules/guardrails/service.py, docs/getting-started.md, tests
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-23: scanners/pipeline/service/api/checks wiring, migration 0011, quarantine route (D-0154), getting-started updated; test_guardrails_events_live.py 2 passed on real Postgres (test_ac_inj_06 fixed: upload departments); AC-INJ-01 fintech-eval re-ingest 2026-12-22: RC-EDGE-FP ready, RC-EDGE-INJ quarantined. Follow-ups TD-0063. Evaluator PASS round 2.
