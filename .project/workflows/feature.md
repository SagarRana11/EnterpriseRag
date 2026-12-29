# Workflow: Feature

Rules: [constitution](../constitution.md). Gates G1–G5 are defined there.

## Roles
- **Planner** ([plan-feature skill](../../.claude/skills/plan-feature/SKILL.md), ADR-0007): from the owner's one-line intent, grills (≤3 rounds), writes `hld.md` + HLD diagram for owner confirmation, then drafts the spec; reads spec; writes `plan.md`, `tasks.md`; lists risks and open questions. No code. Groups up to 3 consecutive, dependent tasks into a batch with `Batch: B<n>` (D-0054). Lists each task's `Seams:` (seam: catches / misses); the owner confirms them with the plan (D-0071).
- **Developer**: one approved task, or one batch, at a time; writes tests red → green at the task's seams only (conventions, D-0071) and removes fake-based tests its seam tests now cover; runs `make verify`; fills `Evidence:`.
- **Diagrammer** ([agent](../../.claude/agents/diagrammer.md), ADR-0007): archify diagrams only; HLD at planning, per-module + progress snapshot after G4, on demand.
- **Evaluator**: fresh-context subagent given only spec, task (all tasks of the batch), diff and verify output, never the developer's conclusions. Re-runs `make verify` itself. Checks requirements, business rules, architecture (C-ARCH-1..3), security, code quality, test validity (tests at agreed seams, mocks only for external ports, no duplicate coverage of one behaviour), regression risk. Findings tagged blocker / major / minor.

## Steps
1. [ ] Planner (plan-feature) grills owner, writes `hld.md`; Diagrammer draws `hld.html`; owner confirms HLD. Spec drafted from [template](../specs/_template/spec.md) in `specs/NNN-slug/`; owner approves; log in `decisions.md`; set `Status: Approved`.
2. [ ] Planner writes plan + tasks. `make verify` (trace check) passes → **G1**.
3. [ ] Developer sets task `[~]`, updates `progress.md`, implements within scope → **G2**.
4. [ ] `make verify` exits 0; tests reference AC IDs → **G3**.
   Batch: repeat steps 3–4 per task (targeted tests + `make verify` each), then run `make verify-integration` once for the batch.
5. [ ] Evaluator reviews (once per batch, over the whole batch diff). Developer fixes → re-evaluate. After 3 rounds with blockers left: stop, escalate to owner. Accepted findings logged in `decisions.md` → **G4**.
6. [ ] Diagrammer (mode `task`) updates module diagrams and adds a progress snapshot under `docs/architecture/diagrams/`. Fill `Evidence:` per task, mark `[x]` (batched tasks together, after G4), one commit per batch, update `progress.md`, record learnings / technical debt, `make verify` → **G5**.
7. [ ] All tasks `[x]` → owner confirms → spec `Status: Implemented`.
8. [ ] Milestone done → automatically run the `plan-feature` skill for the next roadmap step (or the next phase, when this milestone ends a phase), starting from the roadmap's description of it; the owner still answers the grilling and approves (D-0073). Manual `/plan-feature` stays available any time.
