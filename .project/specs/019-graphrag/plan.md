# Plan: GraphRAG (GRF)

## Technical approach
See the [shared HLD](../018-tables-sql/hld.md). Extraction results are cached in Postgres; Neo4j is a projection of that cache that can be rebuilt without the LLM.

## Affected modules
- `modules/graphrag` (new): `extract.py` (prompt, clean-up, document codes), `store.py` (port and Neo4j adapter), `models.py`, `repository.py`, `indexer.py`, `sweep.py`, `jobs.py`, `service.py`, `schemas.py`, `api.py`, `telemetry.py`.
- `modules/chunking`: `ChunkReader` in `service.py`; an "indexed" listener called by the index job.
- `modules/agent`: `needs_graph` flag; the `lookup` node of spec 018 takes a second source.
- `main.py`, `worker.py`: wiring.

## Architecture changes (ADR links)
[ADR-0011](../../../docs/adr/0011-graph-per-department-extraction.md).

## Database changes
Alembic `0016_graphrag`: `graph_departments`, `graph_extracts`, `graph_index_state`. Neo4j: uniqueness constraint on `Entity.uid`, full-text index on `Entity.name` and `Entity.part`, created on first use.

## API / contract changes
`GET /admin/graph/departments`, `PUT /admin/graph/departments/{id}` (Super Admin). SSE as in 018.

## Integration points
Neo4j 5 Community, the configured LLM (`GRAPH_EXTRACT_MODEL` on Ollama).

## Implementation sequence
Batch B1 (001-003), batch B2 (004-006). See [tasks.md](tasks.md).

## Testing strategy
Extraction clean-up by unit tests. Store, isolation and jobs against real Neo4j, Postgres and Qdrant with a scripted LLM, each test under its own random tenant. One live run with Ollama.

## Risks and trade-offs
- Same thing under two names stays two nodes; document codes reduce this for documents.
- Copies per department use more storage; accepted for isolation.
