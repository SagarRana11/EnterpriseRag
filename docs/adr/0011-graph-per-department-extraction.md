# ADR-0011: Graph per department, extracted in a cached background job

- ID: ADR-0011
- Status: Accepted
- Date: 2026-12-24
- Accepted by / on: sagar rana (delegated, D-0170) / 2026-12-24
- Related specs: [019 GraphRAG](../../.project/specs/019-graphrag/spec.md)
- Supersedes / Superseded by: settles the "approach TBD" of [ADR-0003](0003-graphrag-neo4j.md); follows [ADR-0009](0009-collection-per-department.md)

## Context
ADR-0003 chose Neo4j and left extraction open. ADR-0009 separates departments physically in Qdrant. Neo4j Community has one user database, so the same is not possible there.

## Problem
Keep departments apart in one graph database, and extract relations with a slow local model without delaying search.

## Decision
- Every node and relation carries `tenant_id` and `department_id`. A node is unique per tenant, department and name. No relation crosses departments. A document in two departments is written twice.
- All Cypher is fixed text in one adapter, and each query filters tenant, department and classification at every hop. Results are checked again against ingestion before use.
- Extraction is a separate job after indexing, switched on per department by a Super Admin. It works in small batches and caches results per chunk text in Postgres. Neo4j is rebuilt from that cache.
- Entity and relation types are fixed lists. Document codes are linked without the LLM.

## Alternatives considered
- Shared entities with filtered evidence: better links across departments, but a name can reveal another department's content.
- Neo4j Enterprise: a database per department, but a commercial licence and more memory.
- Extraction inside the index job: a slow or failing model would delay search.

## Consequences
- Isolation is by filter, not physical. Isolation tests on every query are required.
- Links between departments are not found.
- The cache holds entity names from redacted text in Postgres; it is removed with the document.
