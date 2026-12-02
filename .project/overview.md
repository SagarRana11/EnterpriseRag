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
- Phase 1: Dockerized modular monolith with all capabilities. Phase 2: microservices conversion. Deploy on GCP, free tier where feasible.

## Non-goals
TBD - Requires confirmation.

## Users
| Role | Confirmed |
|---|---|
| Admin (one role) | Only role that can see documents. Further jobs TBD. |
| Platform user | Queries the platform. Citation visibility: deferred (D-0006). |

## System boundaries
- In: platform backend, frontend, ingestion, retrieval, agents, evaluation, guardrails, observability.
- External: OpenAI API, Cohere API, Langfuse, GCP. Others TBD.

## Constraints
- Single tenant. JWT auth. No PII. No deadline. Team of 1. Sole approver: sagar rana.
- Free-tier cloud where feasible. Compliance, performance targets, retention: TBD - Requires confirmation.
