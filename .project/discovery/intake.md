# Project Intake: EnterpriseRag

Status: Complete for Checkpoint 1 (batches 1-2 answered 2026-12-03). Labels: **Confirmed** = stated by human; **TBD** = TBD - Requires confirmation.

## 1. Purpose (Confirmed)
Design, develop and deploy a domain-independent Enterprise Conversational and Agentic RAG platform that ingests, processes and understands heterogeneous sources and returns accurate, context-aware, source-grounded responses.

## 2. Users and jobs-to-be-done
- Confirmed roles: one **Admin** role; all others are **Platform users**.
- Confirmed (D-0003): only Admin can see documents. Platform users query the knowledge base.
- Open question: may Platform users see citation snippets/source titles in answers (needed for 'source-grounded')? TBD - Requires confirmation.

## 3. Core capabilities (Confirmed, release split TBD)
- Ingestion of PDFs, documents, spreadsheets, audio, video.
- Modern chunking strategies; efficient storage; advanced retrieval.
- Conversational intelligence: distinguish small talk vs knowledge queries.
- Agentic RAG L1/L2: intent classification, query planning, tool calling, multi-step retrieval, dynamic retrieval routing, self-correction.
- Evaluation (retrieval quality), guardrails (hallucination reduction), observability (agent decisions).

Release scope (Confirmed): all capabilities above built in Phase 1. Only the microservices conversion is Phase 2. Phase 1 code must be structured to support that later split.
Non-goals: TBD - Requires confirmation.

## 4. Constraints
- Confirmed: cloud deployment on free-tier resources wherever feasible.
- Single tenant (Confirmed).
- Confirmed: no PII; no deadline; team of 1.
- Compliance, performance targets: TBD - Requires confirmation.

## 5. Technology
- Confirmed: Phase 1 = Dockerized modular monolith; Phase 2 = microservices.
- Confirmed stack (versions TBD):
  | Concern | Choice |
  |---|---|
  | Backend | Python + FastAPI |
  | Frontend | React |
  | LLM | OpenAI / Claude |
  | Agent orchestration | LangGraph |
  | Embeddings | BGE / OpenAI |
  | Reranking | BGE / Cohere |
  | Vector DB | Qdrant |
  | Relational DB | PostgreSQL |
  | Keyword search | BM25 |
  | Document parsing | Docling |
  | Audio transcription | Whisper |
  | Evaluation | RAGAS + DeepEval |
  | Guardrails | NeMo Guardrails |
  | Observability | Langfuse |
  | Containers | Docker |
- Confirmed defaults (D-0002): LLM = OpenAI; embeddings = OpenAI; reranking = Cohere; BM25 = `rank_bm25` library. Claude / BGE remain alternates (role TBD).
- Video (D-0002): audio transcription (Whisper) plus frame and vision analysis. Vision model: TBD.

## 6. Data, retention, privacy
- Confirmed: no PII. Document visibility: Admin only.
- Retention: TBD - Requires confirmation.

## 7. AuthN / AuthZ
- Confirmed: JWT-based login; roles Admin and Platform user; no multi-tenancy.
- Permission matrix per role: TBD - Requires confirmation.

## 8. External integrations
From stack: OpenAI API, Anthropic API, Cohere API, Langfuse. Others: TBD.

## 9. Deployment
- Confirmed: Docker; cloud platform, free tier. Provider: **GCP** (Confirmed). Specific services and environments (dev/staging/prod): TBD - Requires confirmation.

## 10. Approvers
Confirmed: the project owner (sagar rana) is sole approver of specs, architecture and releases.

## Repository state
- One commit with `README.md` (`# EnterpriseRag`); README was deleted in working tree; restored on owner's instruction 2026-12-03.
