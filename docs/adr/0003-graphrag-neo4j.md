# ADR-0003: GraphRAG on Neo4j

- ID: ADR-0003
- Status: Accepted
- Date: 2026-12-03
- Accepted by / on: sagar rana / 2026-12-03 (D-0017)
- Related specs: none yet
- Supersedes / Superseded by: -

## Context
Owner requires SQL/Graph retrieval in the router and chose Neo4j in Phase 1 (D-0016).

## Problem
Answer relationship and multi-hop questions that chunk retrieval handles poorly.

## Decision
Ingestion extracts entities and relations (LLM-based, approach TBD - Requires confirmation) into Neo4j, linked to chunk IDs. Retrieval router can issue validated, parameterised graph queries (no free-form LLM Cypher without validation). Neo4j sits behind a graph adapter (C-ARCH-3).

## Alternatives considered
- Postgres-based graph tables: fewer containers, weaker graph querying.
- Defer GraphRAG: rejected by owner.

## Consequences
- Extra container and memory on the 8 GB target; extraction adds LLM cost per document.
- Graph query validation required (guardrails).
