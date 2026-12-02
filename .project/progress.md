# Progress

## Current state
Phase: Phase 1, roadmap step 1 (Foundation): implementing
Active spec: specs/001-platform-foundation (Approved)
Active task: FND-002 [ ] (FND-001 [x])
Blockers: none
Open decisions: citation visibility (D-0006); TBDs in `discovery/intake.md` (retention, vision model, Whisper hosting, Langfuse hosting, GCP services, environments, performance targets, non-goals, L1/L2 boundary, BM25 persistence, fusion method)
Next action: FND-002 settings, logging, .env.example (TDD, AC-FND-03/11)

## Session log (newest first, keep last 5)
### 2026-12-03 (session 2)
Done: D-0012, D-0013 logged; spec 001 drafted and approved (Next.js frontend); FND-001 complete (evaluator: 0 blockers)
Tests run: make verify -> exit 0; pytest -k ac_fnd_01 -> 22 passed; ruff, mypy clean
Files modified: .project/specs/001-platform-foundation/*, decisions.md, tech-stack.md, conventions.md, progress.md, backend/*
Notes: spec stays Draft until owner approval

### 2026-12-03
Done: Phase 0, 1B intake, Checkpoints 1-2 approved (D-0001..D-0007), Phases 3-10 (architecture, ADRs 0001-0002 Proposed, spec templates, workflows, glossary, roadmap, check scripts, Makefile)
Tests run: make verify -> exit 0 (trace: 0 specs, 0 errors; links: 0 broken). Fixture tests: both checks exit 1 on planted failures.
Files modified: AGENTS.md, CLAUDE.md, README.md (restored + link), Makefile, scripts/, docs/adr/, .project/*
Notes: no application code exists
