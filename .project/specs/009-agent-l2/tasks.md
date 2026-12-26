# Tasks: Agent L2 and query enhancement (AGL)

Task IDs: `Milestone/task-name/NNN` (D-0023). Batches per D-0054. Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked.

- [~] Retrieval/search-many/001 `search_many`: multi-query + HyDE dense, RRF merge, dedupe, rerank once, MMR
  - Covers: FR-AGL-04, AC-AGL-05
  - Depends on: -
  - Batch: B1
  - Seams (D-0071):
    - `SearchService.search_many` with fake encoders/reranker + real Qdrant: catches fusion, dedupe, tenant filter per query, single rerank; misses answer quality.
  - Output: retrieval/service.py, tests
  - Verify: make verify && make verify-integration
  - Evidence: 2026-12-24. test_retrieval_search_many.py; test_retrieval_search_many_live.py (AC-AGL-05).
- [~] Agent/l2-graph/002 Complexity flag, plan, enhance, retrieve_many, evaluate, reformulate, fallback, steps, settings
  - Covers: FR-AGL-01, FR-AGL-02, FR-AGL-03, FR-AGL-05, FR-AGL-06, FR-AGL-07, FR-AGL-08, BR-AGL-01, BR-AGL-02, BR-AGL-03, BR-AGL-04, NFR-AGL-01, NFR-AGL-03, AC-AGL-01, AC-AGL-02, AC-AGL-03, AC-AGL-04
  - Depends on: Retrieval/search-many/001
  - Batch: B1
  - Seams (D-0071):
    - `run_turn` with fake LLM + fake search: catches routing L1/L2, loop cap, fallback, steps; misses model quality.
  - Output: agent/{graph,prompts,schemas,service}.py, core/config.py, .env.example, tests
  - Verify: make verify
  - Evidence: 2026-12-24. test_agent_l2.py (AC-AGL-01..04).
- [ ] Agent/l2-telemetry/003 Level label, retry-loop histogram, dashboard, docs, live complex-question run
  - Covers: NFR-AGL-02, AC-AGL-06, AC-AGL-07
  - Depends on: Agent/l2-graph/002
  - Batch: B2
  - Seams (D-0071):
    - Metrics registry test: catches labels and histogram; misses dashboards.
    - Live run on ingested data: catches AC-AGL-07.
  - Output: agent/telemetry.py, monitoring/grafana/dashboards/agent.json, docs/getting-started.md, integration test
  - Verify: make verify && make verify-integration
  - Evidence:
