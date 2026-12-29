# Spec: GraphRAG

Feature code: GRF
Status: Approved
Approved by: sagar rana (delegated, D-0170)      Approved on: 2026-12-24
Related ADRs: [ADR-0003](../../../docs/adr/0003-graphrag-neo4j.md), [ADR-0011](../../../docs/adr/0011-graph-per-department-extraction.md) · HLD: [shared with 018](../018-tables-sql/hld.md) · Decisions: D-0169, D-0170

## Objective
Answer questions about how things are connected across documents, such as what a policy change affects.

## Problem
Chunk search returns text that resembles the question. A procedure that mentions the policy once is missed, and nothing records which document refers to which.

## Scope
- Extract entities and relations from indexed chunks into Neo4j, per department, in a background job.
- Super Admin switch per department.
- A graph question route in the agent with fixed, parameterised Cypher.

## Non-scope
- LLM-written Cypher, community summaries, graph screens, manual editing of the graph.
- Links between departments.

## Functional requirements
- FR-GRF-01: Super Admin can list departments with their graph setting and progress, and turn the graph on or off per department. Off is the default.
- FR-GRF-02: Turning it on queues every document of the department. Turning it off removes that department's graph.
- FR-GRF-03: After a document is indexed, a job extracts its graph if one of its departments is on. It reads chunks through `chunking.service` and handles at most `GRAPH_BATCH_CHUNKS` per run, then queues itself again, so other jobs are not held up. All LLM work runs in one job at a time across documents, so extraction holds at most one worker slot.
- FR-GRF-04: The LLM returns entities (name, type) and relations (source, type, target) from fixed type lists. Unknown types become `concept` and `related_to`. A relation whose ends are not both named in the chunk is dropped.
- FR-GRF-05: Without an LLM, document codes (such as `LC-POL-001`) found in a chunk give a `references` relation from this document to that one.
- FR-GRF-06: Extraction results are cached per chunk text, so a retry, a re-tag or a re-index does not call the LLM again for unchanged text.
- FR-GRF-07: Entities are one node per normalised name within a tenant and department. Each relation keeps its document, version and chunk.
- FR-GRF-08: A new version, deletion, re-tag or department purge updates the graph; a sweep repairs missed events. Chunks made again for the same version, and a re-tag that failed, count as changes too.
- FR-GRF-09: The classify call also returns `needs_graph`. When set, the agent asks the graph source before retrieval; retrieval still runs. The flag is offered only to callers with the graph on in a department of theirs. `mentions` links are followed only from the entities the question names.
- FR-GRF-10: The graph source finds entities named in the question by full-text search, follows up to `GRAPH_MAX_HOPS` (1 or 2) relations with fixed Cypher (each hop has its share of the relation limit), and returns at most `GRAPH_MAX_EVIDENCE` passages, each with the relations it supports.
- FR-GRF-11 (D-0183, extends FR-CHK-19): All graph jobs and the graph sweep have their own queue (`<main queue>:graph`), apart from parsing and indexing, served by the same worker process with `WORKER_GRAPH_JOBS` jobs at once (default 1). A document is therefore searchable without waiting for graph work; its graph follows when extraction is done. More than one job does not speed up extraction, which stays one run at a time (FR-GRF-03).

## Non-functional requirements
- NFR-GRF-01: Graph queries have a `GRAPH_QUERY_TIMEOUT_S` limit and at most `GRAPH_MAX_RELATIONS` relations per question. Looking up titles of document codes has its own limit of 100.
- NFR-GRF-02: Logs and metrics carry ids, counts and outcome names only.
- NFR-GRF-03: With Neo4j down, the API starts, chat answers from chunks, and indexing is unaffected.
- NFR-GRF-04: Extraction time per chunk is measured and recorded.
- NFR-GRF-05: `graphrag` is reached only through `service` and `schemas` (C-ARCH-1).

## Business rules
- BR-GRF-01: Every node and relation belongs to one tenant and one department, and no relation crosses departments. A document in two departments is written to both.
- BR-GRF-02: A caller gets relations only from departments and classifications in their scope. Documents are checked again with ingestion before the result is returned, including a document whose title is shown beside its code.
- BR-GRF-03: Extraction uses redacted text only (with a cloud provider the whole prompt is redacted again, because titles are not redacted at ingestion), and redaction placeholders never become entities.
- BR-GRF-04: Any failure in the graph route is recorded in `degraded` as `graph` and the turn continues.
- BR-GRF-05: Graph evidence always carries the passage it came from and is cited like any passage.

## User scenarios
Given the graph is on for Loans & Credit, When a user asks "Which documents refer to the Collateral Valuation Policy?", Then the answer names the credit policy and cites it.
Given it is off, Then the question is answered from chunks as before.

## Edge cases
- A chunk the LLM cannot process is skipped and counted; if every chunk of a batch of three or more fails, the job retries.
- More chunks than `GRAPH_MAX_CHUNKS`: only that many are extracted, and the state says so.
- No entity matches: no graph evidence, not a failure.
- Special characters in the question: only words are sent to the full-text index.

## Error handling
Neo4j or LLM unavailable in the job: retry with backoff, then `failed` with a safe message. The sweep tries a failed document again every hour, except when the model gave no usable answer: then a new version, or turning the department off and on, starts again. An error in one document never stops the others.

## Security and permissions
Switch and status routes are Super Admin only. All Cypher is fixed text with parameters; hop count is a checked integer.

## Acceptance criteria
- AC-GRF-01: Only a Super Admin can read or change the switch; others get 403, unknown departments 404.
- AC-GRF-02: Turning it on extracts existing documents; turning it off leaves no node of that department.
- AC-GRF-03: A document over one batch finishes across several runs; a restart does not repeat LLM calls for cached chunks.
- AC-GRF-04: A text that mentions `LC-POL-009` links the two documents with no LLM result.
- AC-GRF-05: A 2-hop question returns the linked document's passage from real Neo4j.
- AC-GRF-06: Another tenant, department or higher classification gets nothing, also after an unprocessed re-tag or deletion.
- AC-GRF-07: Re-tag and new version leave only current relations, and a re-tag makes no LLM call.
- AC-GRF-08: A flagged turn cites graph evidence; an unflagged turn makes no graph call; Neo4j down still answers with `degraded: ["graph"]`.
- AC-GRF-09: Live with the local model on the loans documents: at least 4 of 5 link questions return the expected document in graph evidence; time per chunk recorded.
- AC-GRF-10: Unit: every graph job and the graph sweep belong to the graph queue only, and every graph job is sent to it. Integration (real Redis): a parse job and an index job sent while a graph job runs finish before the graph job does.

## Dependencies
Specs 004, 008, 009, 013 and 018 (agent `lookup` node). Neo4j is already in Compose; `neo4j` driver is already installed.

## Open questions
None.
