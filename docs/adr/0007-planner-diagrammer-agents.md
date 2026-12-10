# ADR-0007: Planner and Diagrammer agents

- ID: ADR-0007
- Status: Accepted
- Date: 2026-12-11
- Accepted by / on: sagar rana / 2026-12-11 (D-0072)
- Related specs: none (cross-cutting, workflow)
- Supersedes / Superseded by: -

## Context
The feature workflow has Planner, Developer and Evaluator roles, but the Planner has no defined tool, and planning gives the owner no short way to understand a feature's concept and HLD before reading spec detail. Architecture diagrams are not kept, per module or over time.

## Problem
The owner wants to state a feature briefly, be interviewed, understand how it will be built, and see the architecture as it grows, without an orchestrator.

## Decision
- **Planner** = project skill `.claude/skills/plan-feature/`, run in the main thread so it can interview the owner: grill (at most 3 rounds) → `hld.md` + HLD diagram, owner confirms → `spec.md`, `plan.md`, `tasks.md` as `Status: Draft`.
- **Diagrammer** = subagent `.claude/agents/diagrammer.md` using the archify skill: HLD at planning time; after each task (or batch) passes the Evaluator, overwrite `docs/architecture/diagrams/modules/<module>.html` and add an append-only snapshot under `docs/architecture/diagrams/progress/`; on demand.
- Developer and Evaluator stay as defined in `workflows/feature.md`. No orchestrator.

## Alternatives considered
- Orchestrator agent driving all roles: rejected by owner (D-0072).
- Planner as a subagent: cannot ask the owner questions mid-run.
- Standalone Agent SDK runtime: more to build; Claude Code roles suffice now.

## Consequences
- Spec folders gain `hld.md` and `hld.html`.
- Feature workflow gains a Diagrammer step after G4.
- Diagrams are generated HTML in the repo; snapshots are never edited.
