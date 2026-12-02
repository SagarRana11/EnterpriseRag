# Architecture

Describes only what is approved. No code exists yet. Module list per ADR-0001 (Accepted).

## System design
- Phase 1 (confirmed): Dockerized modular monolith: one FastAPI backend process plus background worker, React frontend, PostgreSQL, Qdrant, Langfuse, run via Docker Compose (D-0005).
- Phase 2 (confirmed): split modules into microservices. Constitution C-ARCH-1..3 keep this mechanical.
- Deployment target: GCP (services TBD - Requires confirmation).

## Components
Modules (ADR-0001):

| Module | Responsibility | Owns data |
|---|---|---|
| auth | JWT login, roles (Admin, Platform user) | users (Postgres) |
| ingestion | Upload, parse (Docling), transcribe (Whisper), video frame/vision analysis, chunk, embed, index | documents, chunks metadata (Postgres); vectors (Qdrant); BM25 corpus |
| retrieval | Hybrid search (Qdrant dense + `rank_bm25`), fusion, Cohere rerank | none (reads via ingestion interface / index) |
| agent | LangGraph: intent classification, query planning, tool calling, multi-step retrieval, routing, self-correction | agent run state |
| conversation | Chat sessions, history, small-talk vs knowledge routing entry point | conversations, messages (Postgres) |
| guardrails | NeMo Guardrails on input and output | none |
| evaluation | RAGAS/DeepEval suites, datasets, results | eval runs (Postgres) |
| observability | Langfuse tracing wrapper (cross-cutting, in `core`) | none |

Provider adapters (C-ARCH-3): LLM (OpenAI), embeddings (OpenAI), reranker (Cohere), vector store (Qdrant), transcription (Whisper), vision (TBD).

## Data flow
1. **Ingest** (Admin): upload → validate → parse/transcribe/vision → chunk → embed → Qdrant + BM25 index + Postgres metadata.
2. **Query** (any user): conversation → guardrails (input) → agent: classify intent → small talk answered directly, or knowledge query → plan → retrieval (hybrid + rerank), possibly multi-step → generate grounded answer → self-check → guardrails (output) → response.
3. **Trace**: every agent step and LLM call traced to Langfuse.
4. **Evaluate**: offline suites run against retrieval and answers.

Open: BM25 index persistence strategy (in-memory rebuild vs stored): TBD - Requires confirmation.
