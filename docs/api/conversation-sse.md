# Chat SSE contract

How the frontend sends a chat message and reads the streamed answer. Source of truth:
`backend/app/modules/conversation/service.py` (`stream_turn`) and
`backend/app/modules/agent/schemas.py` (specs [008](../../.project/specs/008-agent-conversation/spec.md),
[009](../../.project/specs/009-agent-l2/spec.md); D-0101).

## Request

```
POST /conversations/{conversation_id}/messages
Authorization: Bearer <access token>
Content-Type: application/json

{"content": "What is the leave policy for part-time staff?"}
```

Optional `departments`: a list of department ids, or `"all"` (Super Admin only). Omitted: your own
departments and Org-wide.

Create the conversation first with `POST /conversations` (returns `{"id": ...}`).

Errors before the stream starts are plain JSON, not SSE:

| Status | When |
|---|---|
| 401 | Missing or expired token: refresh and retry |
| 403 | `departments` names one you may not search |
| 404 | Conversation not found or not yours |
| 422 | Body invalid (empty or too long `content`) |
| 429 | Per-user rate limit, or the cooldown after repeated blocked messages; `Retry-After` says how long |

## Response

`200`, `Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`.

Each event is:

```
event: <name>
data: <one-line JSON>

```

`EventSource` cannot send a POST with a bearer header, so read the body with `fetch` and a
stream reader (or `@microsoft/fetch-event-source`), and split on blank lines.

## Events

| Event | Data | Meaning |
|---|---|---|
| `step` | `{"name": StepName}` | The agent started a stage. Show as progress. |
| `token` | `{"text": string}` | Next piece of the answer. Append to the bubble. |
| `trace` | `{"node": Node, "data": object}` | **Admin only** ([spec 010](../../.project/specs/010-agent-trace/spec.md)). What a node decided; follows its `step`. |
| `error` | `{"message": string}` | User-safe failure text. The stream may still end with `done`. |
| `done` | `{"message_id": uuid}` | Answer saved. Last event. |

`StepName` is one of:

| Name | Level | Stage |
|---|---|---|
| `classifying` | L1, L2 | Intent (and complexity) classification |
| `querying_tables` | L1, L2 | A stored table is queried for an exact figure ([spec 018](../../.project/specs/018-tables-sql/spec.md)); passage search follows |
| `exploring_graph` | L1, L2 | Links between documents and entities are followed ([spec 019](../../.project/specs/019-graphrag/spec.md)); passage search follows |
| `planning` | L2 | Question split into sub-questions (≤ 3) |
| `expanding` | L2 | Query expansions and HyDE |
| `searching` | L1, L2 | Retrieval |
| `evaluating` | L2 | Evidence judged sufficient or not |
| `retrying` | L2 | Self-correction loop (≤ 1) |
| `answering` | L1, L2 | Answer generation starts; tokens follow |

Steps carry only a name; details come in Admin-only `trace` events. Small talk and out-of-scope turns
skip straight to tokens after `classifying`.

## Trace events (Admin only)

Sent only when the caller's role is `admin`; never persisted. `Hit` is
`{n, document_id, title, page_start, page_end, section: string[], score, snippet}` (snippet: first
300 chars of the chunk).

| Node | Data |
|---|---|
| `classify` | `{intent, complex, route: "l1"\|"l2"\|"small_talk"\|"out_of_scope"}`; `default: true` after invalid output; `{error}` if the model is down |
| `rewrite` | `{query, rewritten: bool}` |
| `plan` | `{subquestions: string[]}` or `{fallback: "l1"}` |
| `enhance` | `{lanes: [{subquestion, expansions: string[], hyde: string\|null}], hyde_dropped}` or `{fallback: "l1"}` |
| `retrieve` | L1 search: `{loop: 0, queries, hyde_count: 0, hits: Hit[], below_min_score, min_score, degraded}` or `{error}` |
| `retrieve_many` | L2 merged search (all queries fused; no per-lane hits): `{loop, queries, hyde_count, hits: Hit[], below_min_score, min_score, degraded}` or `{loop, error}` |
| `evaluate` | `{loop, judge: "score"\|"llm", sufficient, missing: string[], scores?: number[]}` or `{loop, error}` |
| `reformulate` | `{loop, queries, error?}` (loop counts from 1) |
| `answer` | `{outcome, cited: number[]}` |
| `lookup` | `{sources, used, hits: Hit[], degraded: string[]}`; `sources` and `used` hold `table`, `graph`. Sent only when the question needs one; `classify` then also has `needs` |
| `small_talk`, `decline` | `{}` |

`queries` also holds the message as typed when the search query is a rewrite of it (D-0191). `hits` are the passages sent to the LLM; at least `AGENT_MIN_CHUNKS` (default 5) go when that many are found, the best low-scoring ones filling the places (D-0190), so a hit's `score` can be under `min_score`. `below_min_score` counts those left out for a rerank score under `min_score` (`AGENT_MIN_CHUNK_SCORE`, D-0167).

## Typical sequences

L1 knowledge question:

```
step classifying → step searching → step answering → token… → done
```

L2 complex question with one retry:

```
step classifying → step planning → step expanding → step searching
→ step evaluating → step retrying → step expanding → step searching → step evaluating
→ step answering → token… → done
```

Model down: `step classifying → error → done`; the turn is saved with the outcome `llm_unavailable`.
Unexpected failure: `… → error`, no `done`; the partial text is saved as an `interrupted` message.

## Rules for the client

- Citations are never sent (D-0101): no `[n]` markers, no citations event. Admins read them
  later with `GET /admin/conversations/{cid}/messages/{message_id}/citations`.
- No `done` means the turn was interrupted: keep the shown text, mark it incomplete.
- Unknown event names or step names: ignore them (new ones may be added).
- Closing the connection mid-stream is safe; the backend saves what was streamed.
- Reload history with `GET /conversations/{id}/messages`.
