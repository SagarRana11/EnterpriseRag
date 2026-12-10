# Module design rules

How each backend module is shaped, so new modules start deep and existing ones converge. Basis: [ADR-0006](../docs/adr/0006-module-design-rules.md) (Accepted, D-0074), [ADR-0001](../docs/adr/0001-modular-monolith-module-boundaries.md). Vocabulary: module, interface, depth, seam, adapter, locality, leverage.

Apply when creating a module, adding a job, sweep, port or state machine, or reviewing one (G4 Evaluator checks these).

## Interface
- **MD-1** A module's interface is `service.py` + `schemas.py`; everything else is implementation. Keep the interface small: use cases and DTOs, not wiring helpers (`get_repo`, settings getters).
- **MD-2** Deletion test before adding a file or layer: if deleting it only moves code to its caller, fold it in. A file earns its place by hiding behaviour.
- **MD-3** A rule lives in one place. Validation bounds, role lists, state names: define once, import elsewhere, or pin the copies with a test.

## Seams and adapters
- **MD-4** The consuming module defines the port (Protocol) it needs; the providing module supplies the adapter. A port is justified by two adapters (real + test fake); with one adapter, call the concrete class.
- **MD-5** The composition roots (`main.py`, `worker.py`) build adapters and shared resources (DB engine, queue) once and inject them. A required port missing at startup fails startup; Null adapters live in tests.
- **MD-6** Tests of module A reach module B only through B's interface or a fake B owns (e.g. an auth test helper or a `require_admin` override), never B's models or security internals.

## Jobs and sweeps
- **MD-7** Job logic is Arq-free and raises `core.jobs.RetryLater`; backoff uses `core.jobs.backoff_s`; the Arq function is a thin wrapper decorated with `core.jobs.retryable`. One wrapper: open a session, build deps, call the logic.
- **MD-8** A sweep is `plan_*(repo, now) -> Plan` (read-only, bounded by a batch size, ends its transaction) plus `run_*(plan, ...)` for the network side effects. Tests assert on the plan.
- **MD-9** Test hooks are dependencies, not optional parameters: logic takes `repo`; the job wrapper opens the session. Write `fn(repo, ...)` plus a wrapper, not `fn(ctx, repo=None)`.

## State
- **MD-10** A persistent lifecycle (pending → ... → done/failed) is owned by one module whose transition methods are the only writers of its status fields. Each state is an explicit column value; free-text columns such as `error` carry messages only.
- **MD-11** Test the lifecycle as pure transitions; test orchestration for I/O ordering with fakes that fail at chosen steps.

## Applying to existing code
Known gaps are tracked in [TECHNICAL_DEBT](TECHNICAL_DEBT.md) (TD-0039 chunking, TD-0040 ingestion/auth wiring). Fix a gap when its module is next changed.
