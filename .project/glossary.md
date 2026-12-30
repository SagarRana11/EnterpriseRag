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
| Evidence source | A second way to find evidence beside passage search: `table` (spec 018) or `graph` (spec 019). |
| Query plan | The typed description of a table query that the LLM fills in and the code checks (ADR-0010). |
| Parent-child chunks | Small chunks are searched, the larger chunk around the best one is given to the answer LLM. |
| Context label | Whose data a detected value is: employee, customer, business contact, public figure, sample data or unknown (FR-PII-09). |
| Locked type | A type of personal data the platform always masks at least partly, whatever lower policies say (FR-PII-03). |
| Review copy | The unmasked parsed text of a version with its detections, encrypted; what the uploader sees in the review. |
| Uncertain detection | One whose label would change the action but is not sure; masked with the strictest action until an admin decides (FR-PII-11). |
| Approved value | Personal data that a released document keeps and that was found for the current question (FR-PII-28). |
| Temporary identifier | `<PERSON#1>`: stands for a value in a request to a cloud provider, for one chat turn (FR-PII-29). |
| Alias | `PERSON_1-A7F3`: the same person everywhere in one document, not across documents (FR-PII-07). |
