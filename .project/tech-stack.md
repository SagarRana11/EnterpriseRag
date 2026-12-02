# Tech Stack

All choices confirmed by owner (intake, D-0002). Versions: TBD until code is scaffolded; pin them here when added.

| Concern | Choice | Notes |
|---|---|---|
| Backend | Python + FastAPI | |
| Frontend | React | Build tool TBD |
| LLM | OpenAI (default) | Claude is alternate; role TBD |
| Agent orchestration | LangGraph | |
| Embeddings | OpenAI (default) | BGE alternate; role TBD |
| Reranking | Cohere (default) | BGE alternate; role TBD |
| Vector DB | Qdrant | |
| Relational DB | PostgreSQL | |
| Keyword search | BM25 via `rank_bm25` | |
| Document parsing | Docling | |
| Audio transcription | Whisper | Hosted API vs local model TBD |
| Video frame/vision analysis | TBD - Requires confirmation | Model/provider not chosen |
| Evaluation | RAGAS + DeepEval | |
| Guardrails | NeMo Guardrails | |
| Observability | Langfuse | Self-hosted vs cloud TBD |
| Containerization | Docker | Docker Compose for Phase 1 (D-0005) |
| Cloud | GCP | Services TBD |
| Python tooling | uv, ruff, mypy, pytest | Approved D-0005 |
| Frontend tooling | Vite, TypeScript, ESLint, Prettier, Vitest | Approved D-0005 |
| CI | GitHub Actions: `make verify` on push/PR | D-0009 |
