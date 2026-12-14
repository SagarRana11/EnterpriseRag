# Plan: Agent L2 and query enhancement (AGL)

## Technical approach
See [hld.md](hld.md). `retrieval.service.SearchService.search_many`: encode all queries (dense from HyDE text when given), one `IndexSearch.hybrid` per query in parallel, merge candidates by RRF over per-query ranks, dedupe by (document, version, chunk index), rerank against the main question, MMR as today. Agent graph: extend `Classification` with `complex`; add nodes `plan`, `enhance`, `retrieve_many`, `evaluate`, `reformulate`; state gains `subquestions`, `queries`, `hyde`, `loops`, `missing`; L2 → L1 fallback by routing to `rewrite → retrieve` on node failure. Settings `AGENT_*`. Telemetry `level` label + `agent_retry_loops` histogram.

## Affected modules
`retrieval` (service, telemetry), `agent` (graph, prompts, schemas, telemetry, service), `core/config.py`, `.env.example`, `docs/getting-started.md`, Grafana "Agent".

## Dependencies needing approval
None new.

## Risks
Local model plan/judge quality; L2 latency; RRF over many queries diluting the main question (rerank against main question mitigates).
