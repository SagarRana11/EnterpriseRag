# Plan: Agent trace stream (ATR)

- `agent/schemas.py`: `TraceEvent(type="trace", node, data: dict)`, added to `AgentEvent`.
- `agent/graph.py`: `_trace(node, data)` through the same custom stream writer; called at the end of each node; `_hit_view` builds FR-ATR-02 hits.
- `agent/service.py`: relay `TraceEvent` from the custom stream.
- `conversation/service.py`: `stream_turn` yields `sse("trace", ...)` only when `user.role == "admin"`.
- Tests: graph seam with fake LLM/search (node order, payloads, fallback); conversation seam (admin vs user).
- Docs: `docs/api/conversation-sse.md` trace section.
