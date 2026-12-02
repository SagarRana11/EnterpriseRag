# ADR-0001: Modular monolith with service-ready module boundaries

- ID: ADR-0001
- Status: Accepted
- Date: 2026-12-03
- Accepted by / on: sagar rana / 2026-12-03 (D-0008)
- Related specs: none yet
- Supersedes / Superseded by: -

## Context
Owner confirmed: Phase 1 Dockerized modular monolith, Phase 2 microservices (intake). Team of 1.

## Problem
Build everything in one deployable now without making the Phase 2 split a rewrite.

## Decision
One FastAPI app with modules auth, ingestion, retrieval, agent, conversation, guardrails, evaluation (see [architecture](../../.project/architecture.md)). Each module: own tables, typed service interface, no cross-module internal imports. Background worker for heavy ingestion. Docker Compose orchestrates app, worker, Postgres, Qdrant, Langfuse.

## Alternatives considered
- Microservices from day 1: rejected by owner's phasing; too costly for 1 person.
- Unstructured monolith: makes Phase 2 a rewrite.

## Consequences
- Some duplication of DTOs across module boundaries.
- Boundary violations must be caught in review (G2); an import-lint check may be added later.
