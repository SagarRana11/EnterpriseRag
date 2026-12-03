# Progress

## Current state
Phase: Phase 1, roadmap step 1 (Foundation): implementing
Active spec: specs/001-platform-foundation (Approved, A1)
Active task: FND-003 [ ] (FND-001, FND-002 [x])
Blockers: none
Open decisions: graph extraction approach (ADR-0003); citation visibility (D-0006); TBDs in `discovery/intake.md` (retention, vision model, Whisper hosting, Langfuse hosting, GCP services, environments, performance targets, non-goals, L1/L2 boundary, BM25 persistence, fusion method)
Next action: FND-003 health endpoint incl. Neo4j (TDD, AC-FND-02, AC-FND-12)

## Session log (newest first, keep last 5)
### 2026-12-04 (session 4)
Done: D-0018 Redis caching scope (Phase 2); D-0019 append-only decisions/ADRs + `scripts/check-append-only.py` in `make verify` (tamper test: exit 1); D-0020 LEARNINGS.md + TECHNICAL_DEBT.md registers (C-AI-8); D-0021 specs one at a time, just in time. No code changes.
Tests run: make verify -> exit 0 (trace 0 errors, links 0 broken, append-only 0 errors)
Files modified: .project/decisions.md, constitution.md, LEARNINGS.md, TECHNICAL_DEBT.md, discovery/scope.md, roadmap.md, architecture.md, tech-stack.md, workflows/*, AGENTS.md, Makefile, scripts/check-append-only.py, .github/workflows/verify.yml
Notes: resume at FND-003. Spec 002 (Auth) is drafted only after spec 001 completes, with an owner interview first.

### 2026-12-03 (session 3)
Done: httpx2 (D-0014); scope discovery interview, 12 areas (D-0015, D-0016); overview, tech-stack, architecture, roadmap revised; ADR-0003 (GraphRAG/Neo4j), ADR-0004 (observability) Proposed; spec 001 amendment A1 (FR-FND-10..13, NFR-FND-05, AC-FND-12..15, tasks FND-011, FND-012)
Tests run: make verify -> exit 0; trace check on A1 copy as Approved -> 0 errors; pytest unit -> 33 passed
Files modified: .project/discovery/scope.md, overview.md, tech-stack.md, architecture.md, roadmap.md, decisions.md, specs/001-*, docs/adr/0003-*, 0004-*

### 2026-12-03 (session 2)
Done: D-0012, D-0013 logged; spec 001 drafted and approved (Next.js frontend); FND-001, FND-002 complete (evaluator: 0 blockers)
Tests run: make verify -> exit 0; pytest tests/unit -> 33 passed; ruff, mypy clean
Files modified: .project/specs/001-platform-foundation/*, decisions.md, tech-stack.md, conventions.md, progress.md, backend/*
Notes: spec stays Draft until owner approval

### 2026-12-03
Done: Phase 0, 1B intake, Checkpoints 1-2 approved (D-0001..D-0007), Phases 3-10 (architecture, ADRs 0001-0002 Proposed, spec templates, workflows, glossary, roadmap, check scripts, Makefile)
Tests run: make verify -> exit 0 (trace: 0 specs, 0 errors; links: 0 broken). Fixture tests: both checks exit 1 on planted failures.
Files modified: AGENTS.md, CLAUDE.md, README.md (restored + link), Makefile, scripts/, docs/adr/, .project/*
Notes: no application code exists
