# Architecture

Describes what is approved. Module list per ADR-0001 (Accepted). Scope detail: [scope](discovery/scope.md).

## System design
- Phase 1: Dockerized modular monolith, **local only**: FastAPI API + Arq worker, Next.js frontend, PostgreSQL, Qdrant, Neo4j, Redis. Opt-in Compose profiles: `observability` (Langfuse stack), `monitoring` (Prometheus, Grafana, Loki, cAdvisor, OpenTelemetry collector).
- Tenant-ready (D-0032): every module's records, Qdrant payloads, BM25/Neo4j indexes, stored files and worker jobs carry `tenant_id`; the JWT carries `tenant_id`; one default tenant in Phase 1.
- Later phases (D-0032): Phase 2 multi-tenancy; Phase 3 MCP server and integration surfaces; Phase 4 tool layer; Phase 5 split modules into microservices, deploy to GCP, add Redis semantic caching of embeddings, retrieval results and LLM responses (D-0018).

## Components
| Module | Responsibility | Owns data |
|---|---|---|
| auth | JWT login, Admin-created accounts, roles, rate limiting | users (Postgres) |
| ingestion | Upload + Google Drive connector, versioning, parsing (Docling, OCR), Whisper, video keyframes + vision, quality and security checks; tells other modules when a document changes | documents, versions (Postgres); originals and parsed output (object store) |
| chunking | Chunks (optional parent-child), context, embedding, indexing; the search index and passages for other modules | chunk index state (Postgres); vectors and BM25 (Qdrant, one collection per department) |
| tables | Typed tables from documents; table questions through a checked query plan ([ADR-0010](../docs/adr/0010-structured-table-queries.md)) | data tables, rows, index state (Postgres) |
| graphrag | Entities and relations per department, switched on per department; graph questions ([ADR-0011](../docs/adr/0011-graph-per-department-extraction.md)) | switch, extraction cache, state (Postgres); graph (Neo4j) |
| retrieval | Query enhancement (rewrite, expand, HyDE), hybrid search (dense, BM25) per department, RRF, Cohere rerank, MMR, evidence evaluation | none (reads indexes via ingestion interfaces) |
| agent | LangGraph: intent classification, table and graph evidence beside passage search, L1 routing, L2 planning, decomposition, self-correction (max 2 loops), answer generation with citations, outcome handling (no/partial/conflicting info) | agent run state |
| conversation | Sessions, recent turns + rolling summary, SSE streaming of tokens and steps, feedback, export | conversations, messages, feedback (Postgres) |
| guardrails | Input, ingestion, retrieval, agent, output, conversational, reliability guardrails (NeMo, Presidio, Guardrails AI, PI classifier, validators) | security events |
| privacy | PII policies on three levels, context labels, the uploader's review with admin decisions, release of the approved text, audit log and dashboard numbers ([ADR-0013](../docs/adr/0013-privacy-module-and-approved-values.md)) | categories, policies, reviews, requests, audit log (Postgres); review copies (object store, encrypted) |
| evaluation | Golden set (synthetic + Admin review), offline runs, online sampling, RAGAS/DeepEval | golden sets, eval runs (Postgres) |

Cross-cutting in `core`: config, logging, db sessions, tracing (Langfuse + OpenTelemetry), metrics (Prometheus).

Provider adapters (C-ARCH-3): LLM (OpenAI; Claude fallback), embeddings (OpenAI), reranker (Cohere), vector (Qdrant), graph (Neo4j), transcription (Whisper), vision (OpenAI), Drive.

## Data flow
With `PII_REVIEW_ENABLED` on, step 1 stops after parsing: the version waits (`awaiting_review`) until the uploader approves the masked text, and only that text is chunked, indexed and shown to readers. The original and the unmasked review copy stay in the object store, encrypted. Values that a released document keeps are approved for the question that finds them: they go to a cloud provider and into the answer as they are, everything else goes out as a temporary identifier (`core/guardrails/kept.py`), or as a tag to a cloud embedding provider (`retrieval/embedding.py`, D-0223).

1. **Ingest** (Admin): upload/Drive → ingestion guardrails (PI, PII, malware, quality) → parse/OCR/transcribe/keyframes+vision → chunk (strategy per type) → embed → Qdrant + BM25 + Neo4j + SQL tables; new version supersedes old for answering.
2. **Query** (any user): input guardrails → intent classification → small talk / follow-up / out-of-scope / knowledge → query understanding → enhancement → router (dense, BM25, SQL, graph) → RRF → rerank → MMR → evidence evaluation → generate or retry/decompose (≤2) → output guardrails → SSE stream with citations.
3. **Failure**: retry ×2 → degraded mode → user message → trace + Admin alert.
4. **Observe**: Langfuse traces, OTel spans, Prometheus metrics, Loki logs, security logs.
5. **Evaluate**: offline golden set + online sampling; feedback into Langfuse.

Open: BM25 index persistence; fusion parameters.
