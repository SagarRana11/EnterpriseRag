# Roadmap

Planning only; status lives in [progress](progress.md). Revised after [scope discovery](discovery/scope.md) (D-0016); order approved (D-0017); later phases revised (D-0032). Each step becomes one or more specs.

**Unplanned work (D-0097):** work that comes up outside the plan goes under the step it fits; if it fits none, it gets a new step placed last in the current phase (Phase 1: before the next phase starts), and later step numbers stay as they are.

## Phase 1: modular monolith, local Docker only
All milestones are built **tenant-ready** (D-0032): `tenant_id` on every table, vector payload, index, stored file and job; JWT carries `tenant_id`; one seeded default tenant. Serving multiple tenants starts in Phase 2.

1. **Foundation**: module skeleton, config, Compose (Postgres, Qdrant, Neo4j, Redis), migrations, worker, health; opt-in `observability` (Langfuse) and `monitoring` (Prometheus, Grafana, Loki, cAdvisor, OTel) profiles; instrumentation hooks; full `make verify` + CI.
2. **Auth**: Admin-created accounts, JWT, roles, rate limiting (20 req/min).
3. **Ingestion core**: upload (50 MB), Google Drive connector, versioning, Docling parsing + OCR for all doc formats, ingestion guardrails.
4. **Chunking phase 1**: recursive + structure-aware; embedding; Qdrant + BM25 indexing.
5. **Retrieval core**: dense + BM25, RRF, Cohere rerank, MMR, citations (doc + page/section + timestamp).
6. **Document enrichment** (unplanned, D-0097): picture and diagram description with local vision model, layout-structure fixes, chunk merges ([spec 006](specs/006-picture-description/spec.md)).
7. **Content tracing** (unplanned, D-0097; split back from step 6, D-0099): Langfuse content tracing of ingest and index jobs, dev only ([spec 007](specs/007-content-tracing/spec.md)).
8. **Agent (L1 + L2), conversation and query enhancement** (old steps merged, D-0098): intent classes, single-pass routing, grounded answers, no/partial/conflicting outcomes, memory (turns + summary), SSE streaming with steps; query rewrite, expand, HyDE, planning, decomposition, evidence evaluation, self-correction (≤2), failure degradation. Specs 008 (L1 + conversation) and 009 (L2), D-0100.
9. **Guardrails**: input, retrieval, output, conversational, reliability (NeMo, Presidio, Guardrails AI, PI classifier).
9a. **Department access** (unplanned, D-0126): departments, per-department roles, classification, collection per department, Super Admin cross-department search ([spec 013](specs/013-department-access/spec.md)). Pulls Phase 2's document-level access forward for departments.
10. *(Merged into step 8, D-0098; number kept so later steps keep theirs.)*
11. **Chunking phase 2**: semantic + contextual.
12. **Tables + SQL retrieval; chunking phase 3**: table-aware + parent-child; SQL tool with validators.
13. **GraphRAG**: Neo4j extraction + graph retrieval route (ADR-0003).
14. **Audio/video + chunking phase 4** (out of scope, D-0177; number kept): ~~Whisper, keyframes + vision, timestamp-aware chunks~~.
15. **Evaluation**: golden set (synthetic + Admin review), offline + online, feedback.
16. **Frontend**: chat (streaming, steps, feedback, export) + admin console (users, documents, evaluation, config). May be built incrementally alongside steps 2–15.
17. **Chunking phase 5**: benchmark and optimise strategies; backups (daily) and 90-day retention jobs ([spec 020](specs/020-operations/spec.md)).
18. **Contextual injection risk** (unplanned, D-0097, D-0140): targeted injection rules as signals plus a contextual classifier giving Benign / Suspicious / Malicious for ingested documents ([spec 015](specs/015-injection-risk/spec.md)).

## Phase 2: multi-tenancy (D-0032)
- Tenants and workspaces; tenant-scoped API keys; SSO (OIDC/SAML) + SCIM; per-tenant roles.
- Isolation: Postgres row-level security; Qdrant tenant isolation (payload index or collection per tenant, via ADR); BM25 and Neo4j scoped per tenant; per-tenant file storage prefix.
- Document-level ACLs enforced at retrieval.
- Per-tenant config (models, chunking, guardrails, budgets), quotas, rate limits, fair queueing in the worker, usage metering.
- Tenant admin console; tenant onboarding flow.

## Phase 3: MCP server and integration surfaces (D-0032)
- MCP server exposing the knowledge base per tenant (search, ask with citations, ingest, document status), authenticated by tenant API key / OAuth.
- Public versioned REST + streaming API, SDKs, embeddable chat widget, signed outbound webhooks.
- Embed into host systems (D-0125): trust the host's identity (external OIDC/JWKS or gateway-signed header), pluggable membership source (token claims, host permissions API, SCIM sync) behind the `access` module, group-to-role mapping config.

## Phase 4: tool layer (D-0032)
- Tool registry: OpenAPI/REST, webhook and MCP-client tools registered per tenant; built-in tools (incl. the Phase 1 SQL tool).
- Credential vault (service and on-behalf-of-user), tool policies by role and risk, human approval for write actions, execution limits, full audit.
- LangGraph tool node integrated with the agent; agent-stage guardrails extended to tenant tools.

## Phase 5: microservices + GCP (was Phase 2; D-0032)
- Microservices split along ADR-0001 boundaries; GCP deployment (local + prod environments).
- Redis caching: semantic cache for embeddings, retrieval results and LLM responses; version-keyed + TTL invalidation (D-0018); keys tenant-scoped.
