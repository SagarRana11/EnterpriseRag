# Plan: Contextual injection risk for documents (INJ)

## Technical approach
Rules become signals; a core `ContextualRiskAssessor` scores sections with the existing ProtectAI ONNX model, builds title/heading/section context for candidates, decides by score bands, and sends only the middle band to an LLM judge via the agent `LLM` port (redacted when remote). Ingestion maps the level to `ready` / `ready`+flag / `quarantined`. See [hld.md](hld.md).

## Affected modules
- `app/core/guardrails/injection.py`: tightened `INJECTION_RULES`, signal type; new `risk.py` (port, levels, adapter).
- `app/core/config.py`, `.env.example`: `GUARDRAIL_RISK_LOW`, `GUARDRAIL_RISK_HIGH`, `GUARDRAIL_RISK_CONTEXT_TOKENS`, `GUARDRAIL_RISK_MAX_JUDGED`, judge timeout.
- `modules/ingestion`: `scanners.py` (detector on the assessor), `pipeline.py` (outcomes, event), `models.py` + migration (`injection_risk`, `injection_reason`), `checks.py`, `service.py`/`api.py` (quarantine Suspicious), `jobs.py` (wiring).
- `modules/guardrails/service.py`: accept rail `ingestion_injection` (called via `service` only).

## Architecture changes (ADR links)
None. New port in core per C-ARCH-3; modules talk via `service`/`schemas` only.

## Database changes
Alembic: nullable `document_versions.injection_risk` (text: benign|suspicious|malicious), `injection_reason` (text). No backfill.

## API / contract changes
- Version detail: `injection_risk`, `injection_reason` fields.
- Quarantine action for a Suspicious ready version (route TBD, open question).
- Security events: new rail value `ingestion_injection`. Frontend notified through frontend-sync.

## Integration points
`LLM` port (core/ai), Presidio `TextRedactor`, `guardrails.service`, Langfuse tracing, Prometheus.

## Implementation sequence
1. Labelled set + rule tightening + measure ProtectAI per-section scores → pick `low`/`high` (task 001).
2. Assessor port, adapter, judge, redaction, settings (task 002).
3. Ingestion wiring, columns, event, checks, quarantine action, eval re-run (task 003).

## Testing strategy
- Unit: rules on look-alikes and attacks; assessor with fake model and fake LLM (bands, cap, failures, redaction, no-candidate no-call).
- Integration: live ProtectAI on labelled set (AC-INJ-02); pipeline on real Postgres (AC-INJ-06); fintech-eval re-ingest of the two edge files (AC-INJ-01).

## Risks and trade-offs
- Suspicious documents searchable before review (mitigated by spec 012 chunk rail).
- Judge latency per uncertain section (judge cap).
- Redaction may hide cues from a remote judge; measured on labelled set.
- Thresholds depend on a small labelled set; may need re-tuning as corpus grows.
