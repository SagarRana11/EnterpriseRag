# Plan: Agent L1 and conversation (AGT)

## Technical approach
See [hld.md](hld.md). `core/ai/llm.py` LLM port + Ollama/OpenAI adapters over the `openai` SDK (OpenAI-compatible base URL for Ollama). `agent/graph.py` LangGraph `StateGraph`: nodes classify, smalltalk, decline, rewrite, retrieve, answer; `agent/prompts.py`; `agent.service.run_turn` yields `AgentEvent` (step/token/citations/done/error). `conversation/` models + alembic 0007, repository, memory builder, service, `api.py` SSE via `StreamingResponse`. `main.py` wires LLM, retrieval search into agent, agent into conversation. Telemetry: `agent/telemetry.py` (Prometheus) + Langfuse via core tracing.

## Affected modules
`core/ai`, `core/config.py`, `agent`, `conversation`, `main.py`, alembic, `.env.example`, `docs/getting-started.md`, Grafana dashboard (agent panel).

## Dependencies needing approval
`langgraph` (approved D-0100). No SSE library (plain `StreamingResponse`) unless owner prefers `sse-starlette`.

## Risks
Local model JSON reliability (retry + fallback); latency with local LLM; LangGraph streaming of tokens from inside nodes (use custom stream mode / async queue).
