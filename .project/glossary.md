# Glossary

| Term | Meaning in this project |
|---|---|
| RAG | Retrieval-Augmented Generation: answer using retrieved source content. |
| Admin | The single privileged role; only role that can see documents (D-0003). |
| Platform user | Any non-admin authenticated user; queries the platform. |
| Milestone | One numbered roadmap step (e.g. Foundation, Auth); has one spec and one branch (D-0022). Not a code module. |
| Chunk | Unit of a parsed source stored and retrieved for grounding. |
| Hybrid retrieval | Dense (Qdrant) + keyword (BM25) search, fused, then reranked (ADR-0002). |
| Reranking | Re-scoring retrieved chunks with a cross-encoder model (Cohere). |
| Intent classification | Deciding whether a message is normal conversation or a knowledge query, and which kind. |
| Query planning | Breaking a query into retrieval/tool steps. |
| Dynamic retrieval routing | Choosing retrieval sources/strategy per query. |
| Self-correction | Agent checks its retrieval/answer and retries when insufficient or ungrounded. |
| Level 1 / Level 2 Agentic RAG | Owner's capability levels; exact boundary TBD - Requires confirmation. |
| Guardrails | Input/output policy checks (NeMo Guardrails). |
| Grounded / source-grounded | Answer content supported by retrieved sources. |
