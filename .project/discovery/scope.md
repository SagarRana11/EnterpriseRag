# Scope Discovery

In-depth scope interview (D-0015). Each answer is **Confirmed** (owner) unless marked TBD. Feeds revised specs and roadmap.

## Status
Complete 2026-12-03. Consolidated into overview, tech-stack, architecture, roadmap (D-0016). Non-goals confirmed in D-0017.

## Areas
1. Users and roles
2. Ingestion
3. Chunking and storage
4. Retrieval
5. Conversation and agent
6. Guardrails
7. Evaluation
8. Observability
9. Frontend
10. Non-functional (performance, scale, cost)
11. Deployment and operations
12. Non-goals

## 1. Users and roles
- Admin creates all Platform user accounts; no self-signup. (Confirmed)
- Only Admin can upload documents and see uploaded documents. (Confirmed, reaffirms D-0003)
- Platform users' questions are answered from everything ingested: one shared knowledge base. (Confirmed)

## 2. Ingestion
- Sources: Admin file upload via UI; Google Drive connector. (Confirmed)
- Changes: versioning: old versions kept, answers use latest. (Confirmed)
- Max file size: 50 MB. (Confirmed)
- Corpus size Phase 1: small, < 1k files. (Confirmed)
- Document formats: PDF incl. scanned (OCR), DOCX, PPTX, XLSX, CSV, HTML, Markdown, TXT. (Confirmed)
- Media formats: MP3, WAV, M4A, MP4, MOV. (Confirmed)
- Images inside documents: OCR text only, no vision description. (Confirmed) Note: video still gets frame/vision analysis (D-0002).
- Spreadsheets: chunked as text AND agent gets a SQL/pandas tool to compute over tables. (Confirmed)

## 3. Chunking and storage
- Chunking delivered in five phases (Confirmed):
  1. Recursive + document-structure-aware
  2. Semantic + contextual chunking
  3. Parent-child + table-aware
  4. Audio/video timestamp-aware
  5. Benchmark and optimise all strategies
- Strategy selection: automatic per content type, overridable by config. (Confirmed)
- Video frames: scene-change keyframes, analysed by OpenAI vision (GPT-4o class). (Confirmed)

## 4. Retrieval
Query pipeline (Confirmed):
1. Query understanding
2. Query enhancement: rewrite, expand, HyDE
3. Retrieval router: dense search, BM25 search, SQL/Graph retrieval
4. RRF fusion
5. Reranking (Cohere)
6. MMR diversity selection
7. Evidence evaluation
8. Sufficient → generate answer; insufficient → retry / decompose and retrieve again

- Citations stored per answer: document + page/section + media timestamp. (Confirmed; display to users deferred, D-0006)
- Agent tools: retrieval only (incl. table SQL tool). No web search or code execution for now. (Confirmed)

Answer outcomes:
- No relevant info (Confirmed): reply like "I couldn't find sufficient information in the available documents to answer this question reliably. Could you provide additional details?"
- Conflicting info (Confirmed): present each source by name with what it says, then the AI's assessment.
- Partial info (Confirmed): answer only the supported parts with citations, list explicitly what couldn't be found, ask a clarifying question; never fill gaps from general knowledge.
- Retrieval failure (Confirmed): retry with backoff (2 tries) → degrade (Cohere down: skip rerank; Qdrant or embeddings down: BM25 only) → all retrieval down: "temporarily unable to search documents, please retry" → trace and alert Admin. Degraded answers marked in traces.
- GraphRAG in Phase 1 using **Neo4j** (Confirmed). New infrastructure: needs its own ADR (to draft). Note: 8 GB dev-machine target (D-0013) may be tight with Neo4j + Qdrant + Postgres + Redis.

## 5. Conversation and agent
- Memory: per-conversation recent turns + rolling summary; no cross-session memory. (Confirmed)
- Intent classes: small talk/greeting (no retrieval), knowledge question (retrieval pipeline), follow-up/clarification (uses context, may re-retrieve), out-of-scope/disallowed (declined via guardrails). (Confirmed)
- L1 = intent classification + single-pass routed retrieval. L2 = query planning, multi-step retrieval, decomposition, self-correction loops. (Confirmed)
- Max self-correction/retry loops per question: 2. (Confirmed)
- Delivery: SSE token streaming; UI shows agent steps (searching, reranking...). (Confirmed)

## 6. Guardrails (Confirmed: at nearly all stages)
| Stage | Checks |
|---|---|
| Input (user query) | Prompt injection, jailbreak, input size validation, topic restriction, PII detection, rate limiting |
| Ingestion | Prompt injection in documents, PII detection, malicious document detection, OCR and data quality validation |
| Retrieval | Relevance threshold, confidence-based retrieval, source validation, stale data detection |
| Agent | Tool allowlisting, tool input validation, tool output validation, execution limits, loop detection |
| LLM output | Hallucination detection, faithfulness validation, citation validation, PII leakage detection, toxicity detection |
| Conversational | Context-window/history limits, multi-turn manipulation detection, persona/tone consistency, session limits |
| System reliability | Timeouts + retries + circuit breakers, token/cost budgets, fallback models/degraded modes (e.g. Claude when OpenAI down), health checks + alerting |

Tooling (Confirmed):
| Concern | Tool |
|---|---|
| Input/output rails | NeMo Guardrails |
| PII detection and masking | Microsoft Presidio |
| Structured output validation | Pydantic + Guardrails AI |
| Prompt injection detection | Dedicated classifier + custom validation (open-source classifier, e.g. DeBERTa-based from Hugging Face, run locally on CPU; exact model chosen in guardrails spec) |
| Agent tool restrictions | LangGraph + custom tool policies |
| SQL/Graph query validation | Application-level validators |
| Hallucination/faithfulness evaluation | RAGAS + DeepEval |
| Security testing | OWASP LLM Top 10 |
| Monitoring | Langfuse |

- Rate limiting: per user, default 20 req/min, configurable. (Confirmed)

Note: PII detection is defensive; corpus is expected to contain no PII (D-0003).

## 7. Evaluation
- Offline golden set (on demand / CI) + online sampling of live answers. (Confirmed)
- Golden set: synthetic generation (RAGAS) + Admin review/edit. (Confirmed)
- User feedback: thumbs up/down + comment; stored, sent to Langfuse, visible to Admin. (Confirmed)

## 9. Frontend (Next.js)
- Admin console: user management (create/disable, reset password); documents + ingestion status (upload, versions, re-ingest, delete, per-file status/errors, Google Drive connector setup); evaluation dashboard (golden set review, eval runs, scores, user feedback); config/settings (chunking overrides, rate limits, model choices, budgets). (Confirmed)
- Platform user chat: streaming + agent steps, feedback buttons, export conversation. (Confirmed)
- Not selected: conversation list/history UI. (Confirmed as excluded for now; per-session memory still applies)

## 10. Non-functional
- Latency (p95, L1 questions): first token < 3 s, full answer < 15 s; L2 may take longer. (Confirmed)
- Concurrent users: < 20. (Confirmed)

## 8. Observability (Confirmed)
| Concern | Tool |
|---|---|
| LLM/agent tracing | Langfuse |
| Application metrics | Prometheus |
| Dashboards | Grafana |
| Distributed tracing | OpenTelemetry |
| Error tracking | Sentry |
| Infra/container monitoring | cAdvisor + Prometheus |
| Log aggregation | Grafana Loki |
| Evaluation monitoring | RAGAS + DeepEval |
| Security event monitoring | Custom structured security logs |

## 11. Deployment and operations
- Phase 1 runs **locally in Docker only**. GCP deployment moves out of Phase 1. (Confirmed; changes roadmap step 8)
- Environments: local + prod. (Confirmed)
- Backups: daily (Postgres, Qdrant, Neo4j). Conversations retained 90 days. (Confirmed)
- Sentry: dropped for now. (Confirmed)
- GCP deployment: Phase 2, together with microservices. (Confirmed)
- Resource plan: core stack fits 8 GB dev machine (D-0013); observability/monitoring stacks opt-in via Docker Compose profiles. (Proposed: owner did not pick an option)

## 12. Non-goals
Confirmed (D-0017): multi-tenancy, mobile apps, fine-tuning models, cloud deployment. Already implied: multi-tenancy, cloud deployment in Phase 1, agent tools beyond retrieval, conversation-list UI, vision captioning of document images.

## 13. Caching (Confirmed, D-0018): Phase 2
- Redis-backed caching of embeddings, retrieval results and final LLM responses.
- Matching: semantic only (embedding similarity ≥ threshold; threshold TBD - Requires confirmation).
- Invalidation: keys include knowledge-base version (any ingest/delete bumps it) + TTL (value TBD).
- Only standalone (rewritten) queries are cached; small talk and context-dependent answers are not.
- Open: semantic lookup needs vector search in Redis (e.g. Redis Stack / RediSearch) vs Qdrant collection; decide via ADR in Phase 2.
