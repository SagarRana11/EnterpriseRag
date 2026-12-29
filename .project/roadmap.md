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

## Phase 1 leftovers (D-0193)
Phase 1 is closed with this work left for later. It does not block Phase 2 unless the owner says so. Open tasks keep their marker (`[~]`, `[ ]`) and their specs stay Approved until gates G3-G5 pass. The task files and the debt register hold the detail; this list only groups it.

1. **Owner confirmations**: agent decisions inside D-0184, D-0188, D-0189, D-0190, D-0191 and D-0192; `RETRIEVAL_CANDIDATES` 50/20 or 100 (D-0191); Implemented status for specs whose tasks are all `[x]` (backend [014](specs/014-user-lookup/spec.md), [015](specs/015-injection-risk/spec.md); frontend [004](../../frontend/.project/specs/004-frontend-auth/spec.md), [005](../../frontend/.project/specs/005-drive-admin/spec.md)).
2. **Full checks**: `make verify` (with the frontend build) and `make verify-integration` on the current code, including the LLM-backed tests; the mypy error in alembic 0016.
3. **Not started**: Agent/l2-telemetry/003 ([spec 009](specs/009-agent-l2/tasks.md)): level label, retry histogram, dashboard, live complex-question run.
4. **Evaluator not run**: Retrieval/document-name/008 ([spec 005](specs/005-retrieval-core/tasks.md)); Agent/min-chunks/007 and Agent/both-wordings/008 ([spec 008](specs/008-agent-conversation/tasks.md)); Chunking2/spreadsheet-context/008 ([spec 016](specs/016-chunking-phase2/tasks.md)); WebSearch/excerpt/003 ([frontend spec 007](../../frontend/.project/specs/007-retrieval-search/tasks.md)). [Spec 018](specs/018-tables-sql/tasks.md): the task file records a PASS for 001 only, 002-005 wait for the spec verdict.
5. **Evaluator passed, closing steps left** (evidence, full verify, live checks named in the task, owner confirmation): session 24 (2026-12-24) recorded a PASS for spec [004](specs/004-chunking-indexing/tasks.md) tasks 010-015, [006](specs/006-picture-description/tasks.md), [007](specs/007-content-tracing/tasks.md) task 001, [008](specs/008-agent-conversation/tasks.md) (tasks 001-005), [009](specs/009-agent-l2/tasks.md) (tasks 001, 002), [010](specs/010-agent-trace/tasks.md), [017](specs/017-evaluation/tasks.md) task 009, [020](specs/020-operations/tasks.md) and frontend 006, 010-013; several task files still say "Pending: Evaluator" or have no evidence. Later PASSes: spec 007 task 002, 008 task 006, [019](specs/019-graphrag/tasks.md) task 007, [021](specs/021-risk-review/tasks.md), frontend 014.
6. **Live runs**: `scripts/agent-live-check.py simple` and `complex`; the 20-question latency run (AC-AGT-10); a chat turn with D-0190 and D-0191; browser check of the new frontend screens.
7. **Answer quality**: retail banking recall@8 is 0.79 without a reranker, limit 0.80 ([results](../docs/evaluation/retail-banking/RESULTS.md)); its answer evaluation was not run; recall after D-0189 not measured.
8. **Technical debt**: open items in [TECHNICAL_DEBT](TECHNICAL_DEBT.md). First: TD-0085 (nothing flags a document that lost its text), TD-0086 (repeated logo, second parse run), TD-0059 (PII redaction), TD-0060 (context step on long documents). Before real users: TD-0030 (login rate limit), TD-0075 and TD-0076 (backups).
9. **Repositories**: worker restart and `make infra` for the backup service; uncommitted frontend work on `feat/frontend-auth`; push and merge of the feature branches; frontend-sync run for backend commits after `3c9b81f`.

## Phase 2: hosted platform for many organizations (D-0032, revised by D-0198)
One hosted platform, one shared database. Each step becomes a spec; the frontend parts get specs in the frontend repo.
1. **Organizations** ([spec 022](specs/022-organizations/spec.md)): sign-up, email verification, Super Admin approval, invites, one email per organization, data isolation (Postgres row-level security), jobs and sweeps for every organization.
2. **Plans and usage limits**: a free plan with limits on members, departments, documents, storage and chat; usage counted per organization; fair queueing in the worker.
3. **Hosting**: public deployment of the monolith, domain and TLS, off-machine encrypted backups, monitoring. Pulls the deployment part of Phase 5 forward; the microservice split stays there.
4. **Payments**: paid plans and a payment provider (TBD - Requires confirmation).

Later, not scheduled: SSO (OIDC/SAML) and SCIM, document-level ACLs, per-organization models and guardrails.

## Phase 3: npm chat package and integration surfaces (D-0032, revised by D-0198)
- API keys per organization, limited to chosen departments; public versioned REST + streaming API.
- npm package: chat widget and JavaScript client for the organization's own app. The secret key stays on their server, which gives the browser a short-lived token.
- MCP server exposing the knowledge base per organization (search, ask with citations, ingest, document status), authenticated by API key / OAuth.
- Signed outbound webhooks.
- Embed into host systems (D-0125): trust the host's identity (external OIDC/JWKS or gateway-signed header), pluggable membership source (token claims, host permissions API, SCIM sync) behind the `access` module, group-to-role mapping config.

## Phase 4: tool layer (D-0032)
- Tool registry: OpenAPI/REST, webhook and MCP-client tools registered per tenant; built-in tools (incl. the Phase 1 SQL tool).
- Credential vault (service and on-behalf-of-user), tool policies by role and risk, human approval for write actions, execution limits, full audit.
- LangGraph tool node integrated with the agent; agent-stage guardrails extended to tenant tools.

## Phase 5: microservices + GCP (was Phase 2; D-0032)
- Microservices split along ADR-0001 boundaries; GCP deployment (local + prod environments).
- Redis caching: semantic cache for embeddings, retrieval results and LLM responses; version-keyed + TTL invalidation (D-0018); keys tenant-scoped.
