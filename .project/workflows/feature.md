# Workflow: Feature

Rules: [constitution](../constitution.md). Gates G1–G5 are defined there.

## Roles
- **Planner**: reads spec; writes `plan.md`, `tasks.md`; lists risks and open questions. No code.
- **Developer**: one approved task at a time; writes tests (AC IDs); runs `make verify`; fills `Evidence:`.
- **Evaluator**: fresh-context subagent given only spec, task, diff and verify output, never the developer's conclusions. Re-runs `make verify` itself. Checks requirements, business rules, architecture (C-ARCH-1..3), security, code quality, test validity, regression risk. Findings tagged blocker / major / minor.

## Steps
1. [ ] Spec drafted from [template](../specs/_template/spec.md) in `specs/NNN-slug/`; owner approves; log in `decisions.md`; set `Status: Approved`.
2. [ ] Planner writes plan + tasks. `make verify` (trace check) passes → **G1**.
3. [ ] Developer sets task `[~]`, updates `progress.md`, implements within scope → **G2**.
4. [ ] `make verify` exits 0; tests reference AC IDs → **G3**.
5. [ ] Evaluator reviews. Developer fixes → re-evaluate. After 3 rounds with blockers left: stop, escalate to owner. Accepted findings logged in `decisions.md` → **G4**.
6. [ ] Fill `Evidence:`, mark `[x]`, update `progress.md`, record learnings / technical debt, `make verify` → **G5**.
7. [ ] All tasks `[x]` → owner confirms → spec `Status: Implemented`.
