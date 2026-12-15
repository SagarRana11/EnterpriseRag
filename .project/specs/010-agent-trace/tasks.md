# Tasks: Agent trace stream (ATR)

Task IDs: `Milestone/task-name/NNN` (D-0023). Markers: `[ ]` todo, `[~]` in progress, `[x]` done, `[!]` blocked.

- [~] Agent/trace-events/001 TraceEvent from every node, Admin-only SSE relay, contract doc
  - Covers: FR-ATR-01, FR-ATR-02, FR-ATR-03, BR-ATR-01, BR-ATR-02, NFR-ATR-01, AC-ATR-01, AC-ATR-02, AC-ATR-03
  - Depends on: Agent/l2-graph/002 (spec 009)
  - Batch: B1
  - Seams (D-0071):
    - `run_turn` with fake LLM + fake search: catches node order, payloads, fallback; misses model quality.
    - `ConversationService.stream_turn` with fake agent: catches Admin-only relay.
  - Output: agent/{schemas,graph,service}.py, conversation/service.py, tests, docs/api/conversation-sse.md
  - Verify: make verify
  - Evidence:
- [~] Agent/trace-langfuse/002 Node spans and LLM generations in Langfuse
  - Covers: FR-ATR-04, FR-ATR-05
  - Depends on: Agent/trace-events/001
  - Batch: B1
  - Seams (D-0071):
    - `run_turn` with recording fake Langfuse client: catches span names, nesting order, input/output, content gate; misses real OTel parenting (live check).
    - `OpenAICompatLLM` over httpx mock transport: catches generation fields and usage.
  - Output: core/ai/llm.py, agent/{graph,service}.py, tests/unit/test_agent_langfuse.py
  - Verify: make verify
  - Evidence:
