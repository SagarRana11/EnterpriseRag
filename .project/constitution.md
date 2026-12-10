# Constitution

Permanent principles. **MUST** = mandatory. **SHOULD** = recommended. Change only via [change workflow](workflows/change.md) + owner approval logged in [decisions](decisions.md).

## Architecture
- **C-ARCH-1 MUST**: Phase 1 is a modular monolith. Each module (e.g. ingestion, retrieval, agent, conversation, auth, evaluation) owns its data and exposes a defined interface; no module imports another module's internals or reads its tables. This keeps the Phase 2 microservice split mechanical.
- **C-ARCH-2 MUST**: Cross-module calls go through interfaces that could become network contracts (typed request/response models).
- **C-ARCH-3 MUST**: External providers (LLM, embeddings, reranker, vector DB, transcription, vision) sit behind adapters, so swapping a provider touches one adapter only.
- **C-ARCH-4 MUST**: Significant architectural decisions are recorded as ADRs in `docs/adr/`. Only the owner moves an ADR to Accepted. Accepted ADRs are never edited in substance; supersede with a new ADR.
- **C-ARCH-5 SHOULD**: Everything runs via Docker; local and cloud setups differ only in configuration.

## Maintainability
- **C-MNT-1 MUST**: No new dependency without justification; major dependencies need approval (see Approval boundaries).
- **C-MNT-2 SHOULD**: Prefer small, single-purpose modules and functions; no speculative abstractions.

## Security
- **C-SEC-1 MUST**: Secrets only via environment/secret manager; never committed.
- **C-SEC-2 MUST**: All API endpoints require a valid JWT except login/health. Role checks are enforced server-side.
- **C-SEC-3 MUST**: Only Admin can view documents (D-0003). Platform-user responses must not leak document content beyond what an approved spec allows.
- **C-SEC-4 MUST**: User input and retrieved content pass through guardrails before LLM output is returned.

## Testing
- **C-TST-1 MUST**: New or changed behaviour has automated tests at the task's agreed seams; every AC it covers is named by at least one test (one test may name several ACs) (D-0071).
- **C-TST-2 MUST**: Full regression (`make verify`) passes before a task is complete.
- **C-TST-3 SHOULD**: Retrieval/answer quality changes are measured with the evaluation suite (RAGAS/DeepEval), not judged by eye.
- **C-TST-4 MUST**: Tests do not mock or fake the project's own modules; only external ports, time and randomness are replaced, and every port fake passes that port's contract suite (D-0071).

## AI agent behaviour
- **C-AI-1 MUST**: Never invent stack details, business rules, schemas, contracts, behaviour or progress. Unknown = `TBD - Requires confirmation`.
- **C-AI-2 MUST**: Every rule has one home ([AGENTS.md](../AGENTS.md) ownership); link, don't duplicate.
- **C-AI-3 MUST**: Implement only specs with `Status: Approved`. Set Approved only on explicit owner approval in-session, logged in `decisions.md`.
- **C-AI-4 MUST**: Work one task, or one batch of up to 3 tasks marked `Batch:` in `tasks.md`, at a time; stay inside its scope (D-0054).
- **C-AI-5 MUST**: Never record unfinished work as complete; never claim a check passes without running it.
- **C-AI-6 MUST**: Status lives only in [progress](progress.md).
- **C-AI-7 MUST**: Decision records are append-only. When a decision changes, add a new `decisions.md` entry (and a new ADR if architectural) that names what it supersedes; never edit or delete an existing entry. Accepted ADRs may change only their Status and Supersedes/Superseded-by lines. Enforced by `make check-append-only` (D-0019).
- **C-AI-8 MUST**: Keep [LEARNINGS](LEARNINGS.md) and [TECHNICAL_DEBT](TECHNICAL_DEBT.md) current: add a learning when a mistake, surprise or corrected assumption occurs; add a debt item when debt is discovered or a workaround/deferral is introduced; mark it Resolved (with evidence) when fixed. Never delete entries (D-0020).

## Approval boundaries
Agent MAY autonomously: inspect/analyse code; draft specs, plans, tasks, ADRs (as Proposed); implement tasks from Approved specs; write tests; run validation; update docs.

Owner approval REQUIRED (logged in `decisions.md`) before:
- Approving a spec or accepting an ADR.
- Significant architectural changes.
- Changes to core business rules.
- Destructive or irreversible DB migrations.
- Changes to authentication or authorization policy.
- Adding major dependencies, tools, CI pipelines, or infrastructure.
- Production deployment.
- Destructive repo operations (history rewrite, mass deletion, force push).

## Definition of Done
1. Approved requirements implemented; acceptance criteria satisfied.
2. Business rules enforced as specified.
3. Architecture and conventions respected.
4. `make verify` passes.
5. Security and permission requirements verified by tests or explicit review.
6. No unintended regressions (full regression run).
7. API and data contracts valid.
8. Affected docs and ADRs updated; new learnings and technical debt recorded.
9. Task evidence and `progress.md` updated; trace check passes.
10. Remaining limitations reported explicitly.

Scale to task size; items 4, 6, 10 never dropped.

## Engineering gates
| Gate | Passes when |
|---|---|
| G1 Planning | Spec `Approved`; `plan.md` and `tasks.md` exist; trace check passes for coverage. |
| G2 Implementation | Changes limited to active task (or batch) scope; no ADR-level change without Accepted ADR. |
| G3 Verification | `make verify` exits 0; new/changed behaviour has tests referencing AC IDs. |
| G4 Review | Evaluator (once per batch for batched tasks, D-0054) findings resolved or explicitly accepted by owner in `decisions.md`. |
| G5 Completion | Task `Evidence:` filled, `progress.md` updated, trace check passes. |

A task is marked `[x]` only when G3–G5 pass, never because code was written.
