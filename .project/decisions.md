# Decisions Log

Human decisions and approvals. Newer wins over older. Large architectural decisions become ADRs in [docs/adr](../docs/adr/); this log links to them.

| ID | Date | Decision | Approved by | Scope / links |
|----|------|----------|-------------|---------------|
| D-0001 | 2026-12-03 | Approved Checkpoint 1 structure, with ADRs in `docs/adr/` instead of `.project/adr/`. data-models.md and known-issues.md deferred until they have content. CI and agent hooks to be proposed separately. | sagar rana | [intake](discovery/intake.md) |
| D-0002 | 2026-12-03 | Defaults: LLM OpenAI; embeddings OpenAI; reranking Cohere; BM25 via `rank_bm25`. Video ingestion includes audio transcription plus frame and vision analysis. | sagar rana | [intake](discovery/intake.md), [tech-stack](tech-stack.md) |
| D-0003 | 2026-12-03 | Only Admin can see documents. Single tenant, JWT auth. No PII. No deadline. Team of 1. Sole approver of specs, architecture, releases: sagar rana. | sagar rana | [intake](discovery/intake.md) |
| D-0004 | 2026-12-03 | Restore README.md. | sagar rana | `README.md` |
| D-0005 | 2026-12-03 | Approved Checkpoint 2 governance core, including proposed tooling (uv, ruff, mypy, pytest; Vite, TypeScript, ESLint, Prettier, Vitest; Docker Compose) and module layout. | sagar rana | [constitution](constitution.md), [conventions](conventions.md), [tech-stack](tech-stack.md) |
| D-0006 | 2026-12-03 | Whether Platform users may see citations: deferred, to be decided later. | sagar rana | [overview](overview.md) |
| D-0007 | 2026-12-03 | Agents ask the owner questions interview-style (structured multiple-choice questions), not as free-form lists. | sagar rana | [AGENTS](../AGENTS.md) |
| D-0008 | 2026-12-03 | Accepted ADR-0001 (modular monolith boundaries) and ADR-0002 (hybrid retrieval). | sagar rana | [ADR-0001](../docs/adr/0001-modular-monolith-module-boundaries.md), [ADR-0002](../docs/adr/0002-hybrid-retrieval.md) |
| D-0009 | 2026-12-03 | Add minimal GitHub Actions CI running `make verify`. Claude Code hooks: not now. | sagar rana | `.github/workflows/verify.yml` |
| D-0010 | 2026-12-03 | Roadmap to be rewritten more briefly; order not yet approved. | sagar rana | [roadmap](roadmap.md) |
| D-0011 | 2026-12-03 | Approved roadmap (8 Phase 1 steps + Phase 2 microservices split). | sagar rana | [roadmap](roadmap.md) |
| D-0012 | 2026-12-03 | Foundation choices: Langfuse self-hosted in Docker Compose; Arq + Redis worker queue; SQLAlchemy 2 + Alembic; Python 3.12, Node 22 LTS. | sagar rana | [tech-stack](tech-stack.md), [spec 001](specs/001-platform-foundation/spec.md) |
| D-0013 | 2026-12-03 | Approved spec 001-platform-foundation and its dependency list, amended: frontend uses Next.js instead of Vite (supersedes Vite part of D-0005). Integration tests in separate `make verify-integration` + CI job. Target dev machine 8 GB RAM. | sagar rana | [spec 001](specs/001-platform-foundation/spec.md) |
| D-0014 | 2026-12-03 | Add `httpx2` as dev dependency (Starlette TestClient). | sagar rana | `backend/pyproject.toml` |
| D-0015 | 2026-12-03 | Pause implementation (FND-003 onward). Run an in-depth scope discovery of the whole project first; then revise spec 001 and its tasks. | sagar rana | [scope](discovery/scope.md) |
| D-0016 | 2026-12-03 | Scope discovery answers approved as recorded in discovery/scope.md, including: one shared knowledge base; Admin-created accounts; Google Drive connector; versioning; 50 MB limit; 5-phase chunking plan; full retrieval pipeline incl. GraphRAG on Neo4j; guardrails at all stages with Presidio, Guardrails AI, OSS prompt-injection classifier; observability with Prometheus, Grafana, Loki, OpenTelemetry, cAdvisor (Sentry dropped for now); Phase 1 local Docker only; GCP moves to Phase 2; local + prod envs; daily backups, 90-day conversation retention. New stack items approved. | sagar rana | [scope](discovery/scope.md) |
| D-0017 | 2026-12-03 | Approved revised 15-step roadmap; accepted ADR-0003 and ADR-0004; approved spec 001 amendment A1; Phase 1 non-goals: multi-tenancy, mobile apps, fine-tuning models, cloud deployment. | sagar rana | [roadmap](roadmap.md), [spec 001](specs/001-platform-foundation/spec.md), [ADR-0003](../docs/adr/0003-graphrag-neo4j.md), [ADR-0004](../docs/adr/0004-observability-stack.md) |
| D-0018 | 2026-12-03 | Caching in scope for **Phase 2**: Redis cache for embeddings, retrieval results, final LLM responses; semantic matching only; version-keyed + TTL invalidation; standalone queries only. | sagar rana | [scope](discovery/scope.md) |
| D-0019 | 2026-12-03 | Decision records are append-only: a changed decision gets a new decision entry / ADR that supersedes the old; old records are never changed. Enforced by `make check-append-only`. | sagar rana | [constitution C-AI-7](constitution.md) |
| D-0020 | 2026-12-03 | Maintain `.project/LEARNINGS.md` (institutional lessons, context only, not model training) and `.project/TECHNICAL_DEBT.md` (living debt register) throughout development; agent updates both. `known-issues.md` keeps defects/limitations only. | sagar rana | [LEARNINGS](LEARNINGS.md), [TECHNICAL_DEBT](TECHNICAL_DEBT.md) |
