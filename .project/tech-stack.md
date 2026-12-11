# Tech Stack

All choices confirmed by owner (intake, D-0002). Runtimes: Python 3.12, Node 22 LTS (D-0012). Library versions: pin here when scaffolded.
Scaffolded (2026-12-04): Next.js 16.5, React 19.3, TypeScript 6.0, ESLint 9, Prettier 3.10, Vitest 5.1 (RAG_FRONTEND/package.json, D-0028); backend versions in backend/pyproject.toml.

| Concern | Choice | Notes |
|---|---|---|
| Backend | Python + FastAPI | |
| Frontend | React via Next.js (TypeScript) | D-0013 |
| LLM | OpenAI (default) | Claude is alternate; role TBD |
| Agent orchestration | LangGraph | |
| Embeddings | Local Qwen3-Embedding-0.6B (1024-dim) on Ollama (native Mac app, or Compose profile `ollama` = `ollama/ollama:0.40.21`) via the `openai` SDK's compatible API; OpenAI `text-embedding-3-small` (1536-dim) by `EMBED_PROVIDER=openai` | D-0062, D-0068, D-0075 |
| Reranking | Cohere (default) | BGE alternate; role TBD |
| Vector DB | Qdrant `v1.20.3`, `qdrant-client` | D-0068 |
| Graph DB | Neo4j | GraphRAG (D-0016, ADR-0003) |
| Relational DB | PostgreSQL | SQLAlchemy 2 + Alembic (D-0012) |
| Job queue | Arq + Redis | Background ingestion jobs (D-0012) |
| Caching (Phase 2) | Redis, semantic matching | D-0018; vector-search mechanism TBD |
| Keyword search | Qdrant sparse vectors, FastEmbed `Qdrant/bm25` + IDF modifier | ADR-0005, D-0063, D-0068; replaces `rank_bm25` |
| Chunk tokenizer | `tiktoken` `cl100k_base` | D-0062, D-0068 |
| Document parsing | Docling | |
| Audio transcription | Whisper | Hosted API vs local model TBD |
| Connectors | Google Drive | D-0016 |
| Video frame/vision analysis | OpenAI vision (GPT-4o class), scene-change keyframes | D-0016 |
| Evaluation | RAGAS + DeepEval | |
| Guardrails: input/output rails | NeMo Guardrails | |
| Guardrails: PII detection/masking | Microsoft Presidio | D-0016 |
| Guardrails: structured output | Pydantic + Guardrails AI | D-0016 |
| Guardrails: prompt injection | Open-source classifier (local, CPU) + custom validation | Model chosen in guardrails spec (D-0016) |
| Guardrails: agent tools | LangGraph + custom tool policies | D-0016 |
| Guardrails: SQL/Graph queries | Application-level validators | D-0016 |
| Security testing | OWASP LLM Top 10 | D-0016 |
| LLM/agent tracing | Langfuse | Self-hosted in Docker Compose (D-0012) |
| Metrics | Prometheus | D-0016 |
| Dashboards | Grafana | D-0016 |
| Distributed tracing | OpenTelemetry | D-0016 |
| Container monitoring | cAdvisor + Prometheus | D-0016 |
| Log aggregation | Grafana Loki | D-0016 |
| Security event monitoring | Custom structured security logs | D-0016 |
| Error tracking | Sentry: dropped for now | D-0016 |
| Containerization | Docker | Docker Compose for Phase 1 (D-0005) |
| Cloud | GCP: Phase 2 only; Phase 1 is local Docker | D-0016 |
| Python tooling | uv, ruff, mypy, pytest | Approved D-0005 |
| Frontend tooling | Next.js, TypeScript, ESLint, Prettier, Vitest | D-0005, Vite replaced by Next.js in D-0013 |
| CI | GitHub Actions: `make verify` on push/PR | D-0009 |
