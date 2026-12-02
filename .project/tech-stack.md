# Tech Stack

All choices confirmed by owner (intake, D-0002). Runtimes: Python 3.12, Node 22 LTS (D-0012). Library versions: pin here when scaffolded.

| Concern | Choice | Notes |
|---|---|---|
| Backend | Python + FastAPI | |
| Frontend | React via Next.js (TypeScript) | D-0013 |
| LLM | OpenAI (default) | Claude is alternate; role TBD |
| Agent orchestration | LangGraph | |
| Embeddings | OpenAI (default) | BGE alternate; role TBD |
| Reranking | Cohere (default) | BGE alternate; role TBD |
| Vector DB | Qdrant | |
| Relational DB | PostgreSQL | SQLAlchemy 2 + Alembic (D-0012) |
| Job queue | Arq + Redis | Background ingestion jobs (D-0012) |
| Keyword search | BM25 via `rank_bm25` | |
| Document parsing | Docling | |
| Audio transcription | Whisper | Hosted API vs local model TBD |
| Video frame/vision analysis | TBD - Requires confirmation | Model/provider not chosen |
| Evaluation | RAGAS + DeepEval | |
| Guardrails | NeMo Guardrails | |
| Observability | Langfuse | Self-hosted in Docker Compose (D-0012) |
| Containerization | Docker | Docker Compose for Phase 1 (D-0005) |
| Cloud | GCP | Services TBD |
| Python tooling | uv, ruff, mypy, pytest | Approved D-0005 |
| Frontend tooling | Next.js, TypeScript, ESLint, Prettier, Vitest | D-0005, Vite replaced by Next.js in D-0013 |
| CI | GitHub Actions: `make verify` on push/PR | D-0009 |
