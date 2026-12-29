# Multi-Tenant RAG Platform — High-Level Design

As of 2026-12-06 · Author: sagar rana · Live version: [Claude Doc](https://claude.ai/artifact/LSTKqTLLb5jyhGkKWuGMJu) (this file is an export; edit the live doc, then re-export)

## Overview

The platform is a multi-tenant RAG service. Any organisation can plug it into its own systems in under a day, feed it documents, and expose answers and actions through its own tools. Three capabilities carry the design: **integration** with the customer's stack, **document ingestion**, and **tool usage** (the assistant can call customer APIs, not only read documents).

**Goals**

- One tenant onboards through self-serve: an API key, SSO, a connector or upload, and a working assistant on day one.
- Every answer cites its source chunks and respects the asking user's document permissions.
- Tenants register their own tools (REST/OpenAPI, MCP, webhooks), and the assistant calls them with scoped credentials and human approval where required.
- Hard isolation between tenants for data, keys, quotas and logs.
- The LLM, embedding model and vector store can be swapped per tenant (cloud, BYO key, or on-prem).

**Non-goals (v1)**

- Fine-tuning tenant models.
- A general workflow builder. Tools are single actions orchestrated by the agent, not multi-step pipelines that tenants design.
- Real-time collaborative editing of source documents.

## Current state and phased roadmap

The local project (EnterpriseRag) has completed milestone 1 of Phase 1, Foundation, and Auth is next. Decision D-0032 (6 Dec 2026) keeps advanced RAG in Phase 1, builds it tenant-ready, and puts MCP before the tool layer.

![Phased roadmap: 5 phases, Phase 1 in progress](roadmap.png)

**Tenant-ready** means `tenant_id` is on every table, Qdrant payload, BM25 and Neo4j index, stored file and worker job, and the JWT carries a `tenant_id` claim. Phase 1 seeds a single default tenant, so Phase 2 can add tenants without migrating data.

| Area | Built today |
| --- | --- |
| Infrastructure | FastAPI API + Arq worker; Postgres, Qdrant, Neo4j, Redis in Docker Compose; Alembic (empty baseline); `/health`, `/metrics`; `make verify` + CI |
| Observability | Langfuse, OpenTelemetry, Prometheus, Grafana, Loki, cAdvisor as opt-in Compose profiles |
| Modules | auth, ingestion, retrieval, agent, conversation, guardrails, evaluation: scaffolded, no logic or schema yet |
| Frontend | Next.js app (separate RAG_FRONTEND repo) with a health page |

## Architecture overview

Every tenant request enters through one API gateway. The gateway fixes the tenant context from the token. It then routes to the ingestion plane, the query and agent plane, or the tool gateway, and all three read and write a data layer partitioned by tenant.

![Platform architecture: 3 planes, 1 gateway, shared data layer](architecture.png)

The agent calls tools through the tool gateway, which is the only component that makes outbound calls to tenant APIs. The ingestion and query planes scale independently, so a bulk upload never slows live answers.

## Product integration with customer systems

Tenants connect at four levels, from least to most effort. All of them sit on one versioned public API (`/v1`). That means every surface gets the same auth, quotas and audit trail.

| Surface | Who uses it | What it gives the tenant | Effort |
| --- | --- | --- | --- |
| Embeddable widget (JS snippet, React/RN component) | Product teams | Chat UI on their web or mobile app, themed, with citations | Minutes |
| REST + streaming API, SDKs (TS, Python, Java) | Backend engineers | `POST /v1/query`, `/v1/documents`, `/v1/tools`, SSE/WebSocket streaming | Hours |
| Data connectors | IT / admins | Pull-sync from Google Drive, SharePoint/OneDrive, Confluence, Notion, Slack, S3/GCS, Zendesk, databases | Hours |
| MCP server + outbound webhooks | Platform teams, AI agents | Their own agents query the knowledge base over MCP; events (`document.indexed`, `tool.approval_required`, `answer.flagged`) post to their URLs | A day |

### Identity and access

- **Tenant auth:** API keys (server-to-server) and OAuth2 client credentials. Each key is scoped to a tenant, workspace and permission set (`query`, `ingest`, `tools:invoke`, `admin`).
- **End-user identity:** SSO through OIDC/SAML (Okta, Azure AD, Google). The widget can also take a tenant-signed JWT that carries `user_id` and `groups`. The platform never stores end-user passwords.
- **User and group sync:** SCIM 2.0 keeps groups current. Document ACLs check against these groups at query time.
- **Workspaces:** a tenant can split into workspaces (e.g. HR, Support, Engineering). Each workspace has its own knowledge base, tools and system prompt.

### Tenant onboarding flow

1. Admin signs up. A tenant record is created along with an isolated namespace in the vector store and object storage, plus default quotas.
2. Admin configures SSO/SCIM, or chooses signed-JWT mode for embedded use.
3. Admin adds sources by uploading files or authorising a connector (OAuth into Drive, SharePoint and so on). The first sync starts.
4. Admin registers tools by uploading an OpenAPI spec, pointing at an MCP server, or defining a webhook tool. They also set auth and approval rules.
5. Admin sets the assistant config: model, system prompt, tone, allowed workspaces, guardrails.
6. Admin generates keys and drops in the widget or calls the API. An evaluation playground lets them test questions before going live.

### Integration contracts

- **Idempotency:** writes take an `Idempotency-Key` header. Connector syncs are keyed by the source's document id plus its version.
- **Versioning:** URL major version (`/v1`), additive changes only within a version, 12-month deprecation window.
- **Webhooks:** signed with HMAC-SHA256, retried with exponential backoff for 24 h, with a replay endpoint.
- **Rate limits:** per key and per tenant (token bucket). `429` responses carry a `Retry-After` header.

## Document uploading and ingestion

Ingestion is asynchronous and event-driven. Raw bytes land in object storage first. Then a queue fans each document out through parse → chunk → enrich → embed → index workers, and status streams back to the tenant.

### Upload paths

| Path | How | Best for |
| --- | --- | --- |
| Direct upload | `POST /v1/documents/uploads` returns a pre-signed URL. The client PUTs the file (resumable/multipart above 100 MB), then calls `complete` | Ad-hoc files from the widget or admin console |
| Bulk import | Zip or manifest (CSV/JSON of URLs and metadata) | Initial migration |
| Connector sync | Scheduled pull plus push via source webhooks (Drive changes, SharePoint delta) | Living knowledge bases |
| Push API | `POST /v1/documents` with raw text or JSON records and metadata | Tickets, CRM notes, DB rows |
| Web crawler | Sitemap or seed URL, depth and robots.txt respected | Public help centres |

### Pipeline stages

1. **Accept:** validate type and size, compute a SHA-256 hash, and run an antivirus scan. Duplicates are de-duplicated per tenant. The upload is stored at `s3://<tenant>/<workspace>/raw/<doc_id>/<version>`.
2. **Parse:** pick a parser by type. Layout-aware parsing handles PDF, DOCX, PPTX, HTML, Markdown, XLSX/CSV and email. OCR handles scanned pages and images. Tables are kept as structured text, and headings, page numbers and section paths are captured.
3. **Clean and redact:** strip boilerplate. Optionally detect PII and mask or flag it per tenant policy.
4. **Chunk:** structure-aware chunking that respects headings and tables. The default is ~500–800 tokens with ~10–15% overlap. Each chunk carries parent-section context so the LLM sees where it came from. Strategy is configurable per workspace.
5. **Enrich:** extract metadata (title, author, dates, language, source URL, tags) and an optional LLM-generated summary or keywords per chunk for better recall.
6. **Embed:** batch embedding calls through a model gateway. The model name and version are stored per chunk so re-embedding can run as a background migration.
7. **Index:** write vectors plus sparse/BM25 terms to the search index. Write metadata, ACLs and lineage to Postgres. Every chunk carries `tenant_id`, `workspace_id`, `doc_id`, `version` and `acl_principals`.
8. **Notify:** set the document status (`queued → processing → indexed | failed`), emit `document.indexed`, and surface errors in the console with a retry.

### Sync, versions and deletion

- **Incremental sync:** connectors track a cursor or ETag and process only changed documents. Within a document, only chunks whose hash changed are re-embedded.
- **Versioning:** a new version is indexed alongside the old one. A pointer swaps atomically when the new version is done, so queries never see a half-indexed document.
- **Deletion:** removing a document deletes its vectors, chunks and raw file within an SLA (e.g. 24 h), with an audit record. This supports GDPR "right to erasure".
- **Permissions sync:** connector ACLs (e.g. who can see a Drive file) are re-synced on change and stored as principal lists on the chunk. Retrieval filters on them.

### Scale and failure handling

- Queue: Kafka or SQS, with one partition key per tenant so a large import cannot starve other tenants. Fair scheduling caps concurrent jobs per tenant.
- Workers are stateless and autoscale on queue depth. OCR and parsing run on a separate pool from embedding.
- Each stage is idempotent and retried with backoff. Poison documents go to a dead-letter queue, visible to the tenant.

## Retrieval and generation

Every query is scoped to tenant, workspace and the user's ACL principals before any search runs. Permission filtering is a pre-filter in the index, never a post-filter on results.

1. **Resolve context:** authenticate, load the tenant/workspace config and the user's groups, and pull the conversation history (last N turns plus a running summary).
2. **Rewrite the query:** an LLM turns a follow-up into a standalone question. Optionally it splits multi-part questions into sub-queries.
3. **Hybrid search:** dense vector search and BM25 run in parallel with a metadata filter (`tenant_id`, `workspace_id`, `acl_principals ∩ user_groups`, plus optional date or source filters). Results merge with reciprocal rank fusion, top ~50.
4. **Rerank:** a cross-encoder reranker cuts the set to the top ~8. Neighbouring chunks or the parent section are pulled in when a hit sits mid-section.
5. **Route:** the agent decides whether retrieved context is enough, or whether a tool call is needed (see Tool usage). Pure chit-chat skips retrieval.
6. **Generate:** the prompt combines the tenant system prompt, guardrails, retrieved chunks with ids, tool results and the question. The answer streams over SSE.
7. **Cite and verify:** the answer must reference chunk ids. These map to document title, page or section and a deep link. A grounding check flags claims not supported by any cited chunk. Low-confidence answers say "I don't know" or hand off to a human.
8. **Log:** the query, retrieved ids, scores, tokens, latency and user feedback (thumbs up/down) feed evaluation.

**Caching:** an embedding cache keyed by text hash, and a semantic answer cache per tenant and ACL group with a short TTL. Cached answers are invalidated when a cited document changes.

## Tool usage

Tools let the assistant act and fetch live data from the tenant's systems, such as "check order status", "create a Jira ticket" or "look up leave balance". The platform supplies the registry, credentials vault, execution gateway and agent loop. The tenant supplies the tools.

### Tool types

| Type | How it is registered | Executed by |
| --- | --- | --- |
| Built-in | Enabled per workspace: `search_knowledge_base`, `fetch_document`, `web_search`, `calculator`, `send_email` (via tenant SMTP) | Platform |
| OpenAPI / REST | Upload an OpenAPI 3 spec, then pick which operations to expose and edit their descriptions | Tool gateway calls the tenant API |
| MCP | Register a remote MCP server URL. Its tools are discovered and refreshed automatically | Tool gateway as MCP client |
| Webhook / function | JSON-schema definition plus an HTTPS endpoint. The platform POSTs arguments and expects a JSON result | Tenant endpoint |
| Client-side | Declared by the widget/SDK (e.g. "open page", "fill form"). Executed in the end-user's app | Tenant frontend |

Each tool record stores: name, description (what the LLM reads), input/output JSON schema, auth binding, risk level (`read` / `write` / `destructive`), approval policy, timeout, rate limit, and allowed workspaces and roles.

### Authentication to tenant systems

- **Service credentials:** API key or OAuth client credentials stored in a per-tenant vault (KMS-encrypted) and injected by the gateway. They are never placed in the prompt.
- **On-behalf-of user:** OAuth2 delegated tokens, so the tool runs with the end-user's own permissions in the target system (e.g. their Jira identity). The user is prompted to connect the first time.
- **Signed identity header:** for webhook tools, the gateway sends a signed JWT with `user_id`, `groups` and `tenant_id` so the tenant can authorise the call themselves.

### Agent loop

1. The model receives the question, retrieved context and the list of tools this user may use. The list is filtered by role and workspace, and capped at ~20 tools by a tool-retrieval step when the catalogue is large.
2. The model returns either an answer or one or more tool calls (parallel calls allowed).
3. The gateway validates arguments against the schema, checks policy and rate limits, and executes with a timeout. `write`/`destructive` tools pause for **human approval**: a confirm card in the widget or a `tool.approval_required` webhook.
4. Results are truncated or summarised to a token budget and returned to the model.
5. The loop repeats up to a step limit (e.g. 8 steps / 60 s). Then the model answers, citing both documents and tool results.

### Guardrails

- **Prompt-injection defence:** retrieved text and tool outputs are wrapped as untrusted data. Tools cannot be added or escalated by document content, and outbound URLs are allow-listed per tenant.
- **Least privilege:** a user only sees tools their role allows, and destructive tools default to approval-required.
- **Sandboxing:** any code execution tool runs in an isolated container with no network by default and CPU/memory/time limits.
- **Full audit:** every call logs tool, arguments (PII-masked), caller, approval decision, latency and result status, exportable to the tenant's SIEM.

## Multi-tenancy, security and compliance

Isolation is tiered so small tenants share infrastructure cheaply and regulated tenants get dedicated resources.

| Tier | Vector index | Metadata DB | Object storage | Encryption keys |
| --- | --- | --- | --- | --- |
| Standard (pooled) | Shared cluster, namespace/collection per tenant plus mandatory `tenant_id` filter | Shared Postgres with row-level security | Prefix per tenant | Platform KMS key per tenant |
| Dedicated | Dedicated index/cluster | Dedicated schema or DB | Dedicated bucket | Customer-managed key (BYOK) |
| Self-hosted / VPC | Deployed in the customer's cloud via Helm/Terraform | Customer DB | Customer bucket | Customer KMS |

- **Tenant context everywhere:** `tenant_id` comes from the auth token, never the request body. It is propagated in every service call, queue message and log line. Data-access libraries reject queries without it.
- **Encryption:** TLS 1.2+ in transit, AES-256 at rest, secrets in Vault/KMS.
- **Data residency:** a tenant chooses a region (e.g. India, EU, US) and all storage and inference stay in that region.
- **LLM data policy:** zero-retention agreements with model providers. Tenant data is never used for training. Tenants can bring their own model key or endpoint.
- **Compliance targets:** SOC 2 Type II, ISO 27001, GDPR, and India's DPDP Act. HIPAA is available on the dedicated tier.
- **Audit:** immutable logs of admin actions, document access, queries and tool calls, kept for a configurable retention period and exportable.

## Non-functional requirements, stack and rollout

### Targets (v1, to be confirmed)

| Metric | Target |
| --- | --- |
| Query latency, time to first token | p95 < 2.5 s (no tool calls) |
| Ingestion throughput | 10k pages/min across the platform; a 100-page PDF indexed in < 2 min |
| Availability | 99.9% for query API; ingestion is best-effort with queued retry |
| Scale | 1,000 tenants, 100M chunks, 50 QPS sustained |
| Deletion SLA | Data removed from all stores within 24 h |

### Observability and evaluation

- OpenTelemetry traces span gateway → retrieval → LLM → tools, tagged by tenant. Prometheus/Grafana dashboards track latency, error rate, token spend and queue depth.
- LLM tracing (Langfuse or similar) records each prompt, retrieved chunks and tool calls for debugging.
- Evaluation: per-tenant golden question sets plus offline metrics (retrieval recall@k, faithfulness, answer relevance). Thumbs-down answers feed a review queue. Prompt and model changes are gated on eval regressions.
- Usage metering per tenant: tokens, pages ingested, storage and tool calls. This drives billing and quotas.

### Stack

This is the EnterpriseRag stack as approved in the project's tech-stack and decision records. Rows marked *To decide* have no approved choice yet.

| Layer | Choice | When |
| --- | --- | --- |
| API and services | Python 3.12, FastAPI; modular monolith with microservice-splittable module boundaries (ADR-0001) | In place |
| Background jobs | Arq + Redis | In place |
| Relational DB | PostgreSQL, SQLAlchemy 2 + Alembic; row-level security added for tenancy | In place; RLS in Phase 2 |
| Observability | Langfuse, OpenTelemetry, Prometheus, Grafana, Loki, cAdvisor | In place |
| Frontend | Next.js, React, TypeScript (RAG_FRONTEND repo) | Skeleton; full UI in Phase 1 |
| Containers | Docker Compose, local only | In place; GCP in Phase 5 |
| Document parsing / OCR | Docling | Phase 1 |
| Audio / video | Whisper (hosted vs local to decide); OpenAI vision on scene-change keyframes | Phase 1 |
| LLM and embeddings | OpenAI by default, Claude as alternate, all behind provider adapters | Phase 1 |
| Vector + keyword search | Qdrant (dense) + BM25 via `rank_bm25`, fused with RRF | Phase 1 |
| Reranker | Cohere (BGE alternate) | Phase 1 |
| Graph | Neo4j for GraphRAG (ADR-0003) | Phase 1 |
| Agent orchestration | LangGraph | Phase 1 |
| Guardrails | NeMo Guardrails, Microsoft Presidio, Guardrails AI, open-source prompt-injection classifier | Phase 1 |
| Evaluation | RAGAS + DeepEval | Phase 1 |
| Connectors | Google Drive | Phase 1 |
| Raw file storage | *To decide*: S3-compatible store (MinIO today runs only in the Langfuse profile) | Phase 1 (ingestion) |
| Identity for tenants | *To decide*: SSO (OIDC/SAML) + SCIM provider | Phase 2 |
| MCP server | *To decide*: MCP SDK and transport | Phase 3 |
| Tool credentials | *To decide*: secrets vault for tenant tool credentials | Phase 4 |
| Cache | Redis semantic cache, tenant-scoped keys (D-0018) | Phase 5 |

### Rollout

Phases, their order and the current status are set out in [Current state and phased roadmap](#current-state-and-phased-roadmap), near the top of this doc.
