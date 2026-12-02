# Roadmap

Planning only; status lives in [progress](progress.md). Order **Proposed**, pending owner approval (D-0010). Each step becomes one or more specs.

## Phase 1: modular monolith (all capabilities)
1. **Foundation**: FastAPI + React skeleton in the ADR-0001 module layout; Docker Compose with Postgres, Qdrant, Langfuse; config/env; ruff, mypy, pytest added to `make verify`.
2. **Auth**: JWT login; Admin and Platform user roles; server-side role checks; only Admin can access documents.
3. **Ingestion**: Admin uploads files; Docling parses PDFs/docs/spreadsheets; Whisper transcribes audio; video gets transcription plus frame/vision analysis; content is chunked, embedded (OpenAI) and indexed in Qdrant + BM25, with metadata in Postgres.
4. **Retrieval**: hybrid search (Qdrant dense + `rank_bm25`), fused and reranked by Cohere; returns chunks with source references (ADR-0002).
5. **Agent**: LangGraph agent. L1: intent classification (small talk vs knowledge query) and grounded answers. L2: query planning, tool calling, multi-step retrieval, dynamic routing, self-correction. Conversation history stored.
6. **Guardrails + evaluation**: NeMo Guardrails on input and output; RAGAS + DeepEval suites measuring retrieval quality and hallucination; Langfuse traces of agent decisions.
7. **Frontend**: React chat for Platform users; admin console for uploads and ingestion status.
8. **GCP deploy**: containers on GCP using free tier where feasible; environments and services decided in that step's spec.

## Phase 2: microservices
- Split modules along ADR-0001 boundaries into separate services, turning in-process interfaces into network APIs; each service keeps its own data; deploy on GCP.
