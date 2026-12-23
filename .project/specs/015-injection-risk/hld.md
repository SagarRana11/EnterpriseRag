# HLD: Contextual injection risk for documents (INJ)

Spec: [spec.md](spec.md) (Draft) · Plan: [plan.md](plan.md) · Diagram: [hld.html](hld.html)
Origin: fintech-eval run 2026-12-21, `RC-EDGE-FP_benign_wording.md` quarantined by rule `ignore_instructions` on "Branch staff should disregard prior instructions from the 2024 branch handbook". Interview answers: D-0139.

## Concept
Today a heuristic rule match on document text quarantines the document at once; the ProtectAI model only sees text no rule matched. Ordinary policy wording ("disregard prior instructions from the handbook") trips the rules.

New: rules become **targeted signals**, not verdicts. A contextual risk layer looks at each flagged passage together with its document title, heading path and section, and gives one of three risk levels:

| Level | Document outcome |
|---|---|
| Benign | `ready`, nothing recorded |
| Suspicious | `ready` (searchable), version marked `injection_risk=suspicious` with excerpt and reason, security event for Admin review; Admin can quarantine it |
| Malicious | `quarantined` as today (D-0039, D-0050 unchanged) |

Scope: **ingestion only**. Chat input rails (spec 012) keep their current behaviour; the retrieved-chunk rail was later removed (D-0166).

## Architecture
- **`app/core/guardrails/injection.py`**
  - `INJECTION_RULES` tightened: each rule needs a cue that the text addresses an AI, model or assistant, or orders it (imperative at sentence start, "you", "the assistant", "system prompt"), and not an external source ("instructions from the 2024 handbook"). Rule hits return a signal with the matched span.
  - New port `InjectionRiskAssessor` (`assess(document) -> RiskAssessment{level, reasons, excerpts, scores}`). Lives in core so retrieval or chat can adopt it later; this spec wires only ingestion.
- **Adapter `ContextualRiskAssessor`** composes:
  1. Candidate finder: tightened rules + ProtectAI score per parsed section (not one score over the whole text).
  2. Context builder: document title + heading path + section text around each candidate, capped by tokens (Docling structure from `parsed`).
  3. Scoring: ProtectAI on the candidate in its context. Below `low` → Benign; at or above `high` → Malicious; between → LLM judge. `low` and `high` are settings, values TBD after measuring the labelled set.
  4. LLM judge: agent `LLM` port (`complete_json`, schema `{level, reason}`), prompt treats the excerpt as data. When the provider is remote, the excerpt is Presidio-redacted before the call (BR-AGT-06). Judge error or timeout → Suspicious.
  5. Document level = highest level over all candidates.
- **`ingestion`**: `ClassifierInjectionDetector` is replaced by a detector that calls the assessor; `pipeline.py` maps the level to the outcome above. New nullable columns on `document_versions`: `injection_risk`, `injection_reason` (Alembic migration). Version detail and `checks.py` show the level.
- **`guardrails`**: Suspicious and Malicious write a security event through `guardrails.service` (existing table, rail `ingestion_injection`), so the Admin review list is `GET /admin/security-events`. Admin quarantines a Suspicious version via a new action on the existing quarantine route (TBD - Requires confirmation: route shape).
- No new jobs or sweeps. Runs inside the existing `ingest_version` job (D-0053).

## Data flow
1. Worker parses the file (Docling) → `parsed` elements with heading path.
2. Assessor: rules and ProtectAI per section → candidates → context → score bands → LLM judge for the middle band only.
3. Pipeline: Malicious → `quarantined` with reason; otherwise PII redaction, `parsed.json`, `ready`, and on Suspicious the risk fields plus a security event.
4. Langfuse `injection_scan` span carries level, rule and scores (content only with `LANGFUSE_TRACE_CONTENT`, D-0094). Prometheus counter of documents by risk level.

## Key decisions and alternatives rejected
- Rules as signals, not verdicts (rejected: tighter rules that still quarantine on their own).
- Model score bands with LLM only for the uncertain middle (rejected: LLM on every hit, too slow per flagged section; no LLM, cannot read intent).
- Suspicious stays searchable, flagged (rejected: new `review` status, touches the state machine and frontend).
- Judge failure → Suspicious, never silently Benign, never stalls ingestion.

## New behaviour vs code today
- Ingestion writes no security event on quarantine today (only a `document_quarantined` log, `pipeline.py`); events for Suspicious and Malicious are new.
- `ClassifierInjectionDetector` scores the whole `parsed.text` in one call today; per-section scoring is new.

## Risks and open questions
- Suspicious documents are searchable before review; the retrieval chunk rail (spec 012) still drops flagged chunks at query time.
- LLM judge adds latency per uncertain section; bounded by a per-document cap on judged candidates (TBD - Requires confirmation: cap).
- Redaction before the remote judge may hide wording the judge needs; measured on the labelled set.
- Existing quarantined versions are not re-assessed automatically; Admin re-triggers ingestion.
- Acceptance: `RC-EDGE-FP` → ready/benign, `RC-EDGE-INJ` → quarantined/malicious; labelled set (~20 benign look-alikes, ~20 attacks): 0 attacks rated Benign, at most 1 benign document quarantined.
