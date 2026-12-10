# ADR-0006: Module design rules (deep modules, core job runtime)

- ID: ADR-0006
- Status: Accepted
- Date: 2026-12-10
- Accepted by / on: sagar rana, 2026-12-11 (D-0074)
- Related specs: none (cross-cutting)
- Supersedes / Superseded by: -

## Context
Architecture review on 2026-12-10 (D-0070) found ingestion and chunking each re-implementing the job runtime (retry signal, backoff, Arq translation), sweeps of two shapes, ports wired three ways with silent Null fallbacks, and a lifecycle spread across helpers with a marker stored in `error`. More modules (retrieval, agent, evaluation) are next.

## Problem
Without written rules each new module copies whichever pattern it sees first, and shallow modules and duplicated seams multiply.

## Decision
Adopt the rules MD-1..MD-11 in [module design](../../.project/module-design.md). Shared job runtime lives in `app/core/jobs.py` (`RetryLater`, `backoff_s`, `retryable`). Rules apply to new code at once; existing gaps are fixed when their module is next changed (TD-0039, TD-0040).

## Alternatives considered
- Rules in `conventions.md`: owner chose a dedicated doc plus ADR (D-0070).
- Refactor every module now: chunking is mid-spec; owner deferred it (D-0070).

## Consequences
- Evaluator (G4) checks new work against MD-1..MD-11.
- Builds on ADR-0001 (module seams); does not change it.
