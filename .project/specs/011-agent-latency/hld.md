# HLD: Agent latency reduction

Spec: none (built by owner instruction, D-0109; see TD-0045). Changes the agent graph of [spec 008](../008-agent-conversation/hld.md) and [spec 009](../009-agent-l2/hld.md). Diagram: the [spec 009 HLD](../009-agent-l2/hld.html), redrawn with the new flow (owner choice).

## Concept
A turn makes several LLM calls in a row before the first answer token. This spec cuts that wait in two ways:
1. **One routing call.** `classify` and `rewrite` become one node, `route`, that makes one JSON call returning `{intent, complex, query}`. When there is no history, it does not rewrite and uses the message as the query (already the behaviour of `rewrite` today).
2. **Fast model for control steps.** The routing, plan, enhance, evaluate and reformulate calls use a fast model. Small talk and the answer use the main model. When no fast model is set, everything uses the main model, so the default behaviour is unchanged.

3. **Parallel, merged enhance (D-0110).** Sub-questions are enhanced concurrently, with one call each returning expansions and the HyDE passage, so L2 enhance costs about one call instead of up to 6 in a row.
4. **Background summary refresh (D-0110).** The rolling summary refresh runs after the SSE stream closes, at most one per conversation; shutdown waits for it.

5. **Evidence check by score (D-0111).** `evaluate` asks retrieval for each sub-question's best rerank score over the found passages (`SearchService.coverage`, one rerank request per sub-question, run in parallel) instead of calling the LLM judge (~25 s on a local 7B model). A sub-question is covered when its score >= `AGENT_JUDGE_MIN_SCORE` (0.3); the uncovered ones drive the retry. The LLM judge is used only when reranking is down.

## Architecture
- `core/ai/llm.py`: the factory builds a second `LLM` instance, `fast`, from new settings `LLM_FAST_MODEL` (Ollama) and `LLM_OPENAI_FAST_MODEL` (OpenAI), on the same provider. When a setting is unset, `fast` is the main instance.
- `agent.graph.build_graph(llm, fast_llm, ...)`: the control nodes use `fast_llm`; `small_talk` and `answer` use `llm`. No module seam changes (C-ARCH-1); the `LLM` port is unchanged.
- `agent.prompts`: `ROUTE_SYSTEM` and the `Route` schema replace `CLASSIFY_SYSTEM`, `REWRITE_SYSTEM` and `Classification`.
- Trace (spec 010): one `route` node event that carries intent, complex, route, query and rewritten; Langfuse generations record the model actually used.

## Data flow
L1: route (fast, 1 call) → retrieve → answer (main, streamed). This was 2–3 calls in a row before the first token; it is now 1 fast call.
L2: route → plan → enhance → retrieve_many → evaluate (→ reformulate → retrieve_many) → answer; each control call runs on the fast model.

## Failure handling
- Invalid JSON: retry once, then fall back to `KNOWLEDGE`, not complex, with the raw message as the query (same as the current classify default).
- An empty query: use the raw message.
- LLM unavailable: `LLM_UNAVAILABLE` outcome, as today.

## Key decisions and rejected alternatives
- The merged call is always on, with no flag; the old two-call path is removed.
- Same provider for the fast model; a separate fast provider is rejected as extra config.
- No default fast model is invented (C-AI-1); the owner picks one, e.g. `qwen2.5:3b-instruct`. TBD - Requires confirmation.

## Risks and open questions
- A small model may classify or plan worse. Check on the spec 009 set of 10 complex questions plus follow-ups before choosing a fast model.
- The merged prompt is longer, so a small model may mix up the fields. Keep the schema flat and the prompt short.
