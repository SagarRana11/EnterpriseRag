---
name: plan-feature
description: Planner role for EnterpriseRag (ADR-0007). Turns a one-line feature intent into a short grilling interview, an HLD explainer with an archify diagram, then spec.md, plan.md and tasks.md (Status Draft) in .project/specs/NNN-slug/. Use when the owner says what they want to build, "plan a feature", "new spec", "/plan-feature".
---

# Plan feature

## Triggers (D-0073)
- **Automatic**: when a spec becomes `Implemented` (feature workflow step 8), start this skill for the next roadmap step. If that milestone ends a phase (e.g. Phase 1 modular monolith → Phase 2 microservices), plan the phase transition instead. Take the intent from `roadmap.md`, say which step you picked, then grill as usual; the owner may redirect.
- **Manual**: owner calls `/plan-feature <intent>` any time.

Owner states what to build. You help them understand how it will be done (concept, architecture, HLD), then write the spec folder. Keep it brief: the owner wants understanding, not ceremony.

Rules that bind: never invent project facts, mark unknowns `TBD - Requires confirmation` (C-AI-1); questions interview-style, numbered, recommended answer each, multiple choice where possible (D-0007); no code.

## Steps

1. **Load context (you, not the owner).** Read `.project/overview.md`, `roadmap.md`, `glossary.md`, `architecture.md`, `module-design.md`, related ADRs, and the affected modules under `backend/app/modules/`. Use `.project/specs/004-chunking-indexing/` as the style reference. Next spec number = highest `NNN` in `.project/specs/` + 1. Look facts up; ask only for decisions.

2. **Grill: at most 3 rounds.** Use the grilling format: number each question, give your recommendation, word it so "yes" accepts. Ask the whole frontier each round (scope, users/roles, sources and data, contracts, failure handling, security/PII, dependencies, non-functional limits). Unanswered after round 3 → record as open question in the spec.

3. **HLD explainer → `.project/specs/NNN-slug/hld.md`.** Short, plain language:
   - Concept: what the feature does and the core idea, in a few sentences.
   - Architecture: modules touched or added, their seams (`service`/`schemas` only, C-ARCH-1), ports and adapters, jobs/sweeps (MD-1..MD-11).
   - Data flow: request/job path end to end; data stored where.
   - Key decisions and alternatives rejected.
   - Risks and open questions.
   Dispatch the `diagrammer` agent (mode `hld`) to draw `hld.html` next to it and link it from `hld.md`. Show the owner the summary + link; **stop until they confirm or correct.**

4. **Write docs** from `.project/specs/_template/` (same depth as spec 004):
   - `spec.md`: `Status: Draft`; FR/NFR/BR/AC IDs with the spec CODE; link `hld.md`.
   - `plan.md`: approach, module changes, deps needing approval, risks.
   - `tasks.md`: IDs `Milestone/task-name/NNN` (D-0023); Covers, Depends on, `Batch:` (≤3, D-0054), `Seams:` (D-0071), Output, Verify, empty Evidence.
   Log the interview answers in `decisions.md` (append a new row; never edit old rows, C-AI-7). Run `make check-trace check-links`.

5. **Hand over.** Give the owner a 5-line summary and the paths. Approval (`Status: Approved` + decision row) happens only on the owner's explicit word (C-AI-3). Implementation then follows `.project/workflows/feature.md`.
