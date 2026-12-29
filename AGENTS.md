# AGENTS.md: EnterpriseRag

Domain-independent Enterprise Conversational and Agentic RAG platform: ingest heterogeneous sources (PDF, docs, spreadsheets, audio, video) and answer with source-grounded responses. Python/FastAPI + React, Dockerized modular monolith (Phase 1), microservices later (Phase 2).

## Docs
| Doc | Purpose |
|---|---|
| [constitution](.project/constitution.md) | Rules (MUST/SHOULD), approval boundaries, Definition of Done, gates |
| [progress](.project/progress.md) | **Only** home of current status and next action |
| [overview](.project/overview.md) | Purpose, users, scope |
| [tech-stack](.project/tech-stack.md) | Stack and versions |
| [module-design](.project/module-design.md) | Module shape rules (MD-1..MD-11): interface, ports, jobs, sweeps, state |
| [conventions](.project/conventions.md) | Coding, testing, security, docs conventions |
| [decisions](.project/decisions.md) | Human decisions and approvals |
| [LEARNINGS](.project/LEARNINGS.md) | Lessons discovered while building; avoid repeating mistakes |
| [TECHNICAL_DEBT](.project/TECHNICAL_DEBT.md) | Register of known compromises, workarounds, deferred improvements |
| [intake](.project/discovery/intake.md) | Original requirements interview |
| [getting started](docs/getting-started.md) | Local setup; update when adding services, commands or setup steps (D-0024) |

More: [architecture](.project/architecture.md), [ADRs](docs/adr/), [specs](.project/specs/), [workflows](.project/workflows/), [glossary](.project/glossary.md), [roadmap](.project/roadmap.md).
Created when there is content: `.project/data-models.md`, `.project/known-issues.md`.

## Session start
1. This file is loaded. Read `constitution.md`, `progress.md` and `LEARNINGS.md`.
2. Identify active spec and task from `progress.md`.
3. Load only what the task needs (table below).
4. Inspect relevant source code.
5. List open decisions and dependencies before starting work.

## What to read by task type
| Task type | Read |
|---|---|
| New feature idea | Run the `plan-feature` skill (Planner, ADR-0007) |
| Diagrams | Dispatch the `diagrammer` agent (archify; `docs/architecture/diagrams/`) |
| Feature work | Active spec folder, its linked ADRs, relevant `architecture.md` sections, `conventions.md`, `module-design.md`, open `TECHNICAL_DEBT.md` items for affected areas |
| Bug fix | `known-issues.md`, `TECHNICAL_DEBT.md`, relevant spec (if any), affected code and tests |
| Architecture or contract change | `architecture.md`, related ADRs, `workflows/change.md` |
| New spec | `overview.md`, `glossary.md`, `roadmap.md`, related ADRs |

Do not load every document every session.

## Precedence when sources conflict
1. Human decisions in `decisions.md` (newer wins).
2. Accepted ADRs.
3. Approved specs and contracts.
4. Constitution and conventions.
5. Existing verified implementation behaviour.
6. Agent assumptions.

Live human instruction applies immediately; if lasting, log it in `decisions.md` before session ends. Unrecorded instructions do not bind future sessions. Same-level conflict: stop and report; never choose silently.

## Non-negotiable rules (detail: [constitution](.project/constitution.md))
- Never invent project facts; mark unknowns `TBD - Requires confirmation`. (C-AI-1)
- Implement only specs with `Status: Approved`. (C-AI-3)
- Never cross a human approval boundary without logged approval. (Approval boundaries)
- A task is `[x]` only when gates G3–G5 pass. (Gates)
- Module boundaries must stay microservice-splittable. (C-ARCH-1)
- Decisions and ADRs are append-only: changes get a new record that supersedes the old. (C-AI-7)
- Record lessons in `LEARNINGS.md` and debt (found, introduced, resolved) in `TECHNICAL_DEBT.md` as they happen. (C-AI-8)
- Ask the owner questions interview-style: structured multiple-choice questions, a few at a time (D-0007).

## Verify
`make verify` (exits non-zero on failure; FR-FND-09). Runs:
- `make check-trace`: requirement/task/evidence traceability (`scripts/check-trace.py`)
- `make check-links`: relative links in docs (`scripts/check-links.py`)
- `make check-append-only`: existing decisions and Accepted ADRs unchanged vs git `BASE` (default HEAD) (`scripts/check-append-only.py`)
- `make check-boundaries`: backend modules import each other only via `service`/`schemas` (`scripts/check-boundaries.py`, NFR-FND-02)
- `make check-compose`: core Compose memory limits <= 10 GiB (`scripts/check-compose.py`, AC-FND-15, D-0044)
- `make check-backend`: ruff format/lint, mypy, pytest (unit), pip-audit
- `make check-frontend`: `make verify` in `../frontend` (D-0028); skipped if absent

`make verify-integration` runs container-backed tests (backing services up). CI (`.github/workflows/verify.yml`) runs `make verify` on every push; the container-backed tests run there only when started by hand (D-0213).

## Session end
Follow [handoff](.project/workflows/handoff.md).
