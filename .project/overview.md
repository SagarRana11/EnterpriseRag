# Overview

Confirmed information only. Source: [intake](discovery/intake.md), [decisions](decisions.md).

## Purpose and problem
Domain-independent Enterprise Conversational and Agentic RAG platform. Ingests, processes and understands heterogeneous data sources and delivers accurate, context-aware, source-grounded responses.

## Goals
- High-quality ingestion of PDFs, documents, spreadsheets, audio, video (including frame/vision analysis).
- Modern chunking, efficient storage, advanced (hybrid) retrieval.
- Conversational intelligence: separate normal conversation from knowledge queries.
- Level 1 and Level 2 Agentic RAG: intent classification, query planning, tool calling, multi-step retrieval, dynamic retrieval routing, self-correction.
- Evaluation, guardrails and observability: measure retrieval quality, minimise hallucinations, monitor agent decisions.
- Phase 1: Dockerized modular monolith with all capabilities, run locally only. Phase 2: microservices conversion and GCP deployment (free tier where feasible).
- Detailed scope: [scope discovery](discovery/scope.md).

## Non-goals
Phase 1 (D-0017): multi-tenancy, mobile apps, fine-tuning models, cloud deployment. Also out for now: agent tools beyond retrieval, conversation-list UI, Sentry.

## Users
| Role | Confirmed |
|---|---|
| Admin (one role) | Only role that can upload and see documents. Creates user accounts. Runs evaluation, configures the platform. |
| Platform user | Chats with the shared knowledge base (all ingested content); gives feedback; exports conversations. Citation visibility: deferred (D-0006). |

## System boundaries
- In: platform backend, frontend, ingestion, retrieval, agents, evaluation, guardrails, observability.
- External: OpenAI API (LLM, embeddings, vision), Cohere API, Google Drive. GCP in Phase 2.

## Constraints
- Single tenant. JWT auth. No PII. No deadline. Team of 1. Sole approver: sagar rana.
- < 20 concurrent users; < 1k files; 50 MB max file. p95 L1 latency: first token < 3 s, full < 15 s.
- Daily backups; conversations retained 90 days. Compliance: TBD - Requires confirmation.
