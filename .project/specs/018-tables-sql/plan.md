# Plan: Tables, SQL retrieval and parent-child chunks (TSQ)

## Technical approach
See [hld.md](hld.md). Pure parts first (extraction, typing, plan check, child split), then storage and jobs, then the agent route, then wiring. The composition roots are changed last because the owner's API runs with reload.

## Affected modules
- `modules/tables` (new): `extract.py` (pure), `planning.py` (plan schema, check, prompt), `models.py`, `repository.py`, `indexer.py`, `sweep.py`, `jobs.py`, `service.py`, `schemas.py`, `telemetry.py`.
- `modules/chunking`: `children.py`, indexer, payload, sweep version.
- `modules/retrieval`: parent collapse, `EvidenceSource` result type stays `Hit`.
- `modules/agent`: classify flags, `lookup` node, `EvidenceSource` port.
- `modules/ingestion`: `formulas.py`, `ReadyVersionRef.department_ids`/`classification`.
- `core/jobs.py`: shared per-document lock; `core/config.py`.
- `main.py`, `worker.py`: wiring and event fan-out.

## Architecture changes (ADR links)
[ADR-0010](../../../docs/adr/0010-structured-table-queries.md).

## Database changes
Alembic `0015_data_tables`: `data_tables`, `data_table_rows`, `table_index_state`.

## API / contract changes
- SSE `step` gains `querying_tables` (018) and `exploring_graph` (019); `trace` gains node `lookup`. Unknown steps are ignored by the frontend.
- Qdrant payload gains `parent_index`, `parent_text`.

## Integration points
Ollama or the configured LLM for the plan; Postgres.

## Implementation sequence
Batch B1 (001-003), batch B2 (004-006). See [tasks.md](tasks.md).

## Testing strategy
Pure logic by unit tests. Storage, scope, SQL and jobs against real Postgres. The agent seam with a fake LLM and fake source. One live run with Ollama (AC-TSQ-09) and one retrieval comparison (AC-TSQ-10). Integration tests run on the owner's containers with throwaway databases, so the dev data is kept.

## Risks and trade-offs
- JSONB cells are slower than typed columns; fine for tables up to `TABLE_MAX_STORED_ROWS`.
- Loading an XLSX a second time to fill formulas costs parse time; done only when a formula has no saved value.
