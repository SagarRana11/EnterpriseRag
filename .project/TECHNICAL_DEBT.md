# Technical Debt Register

Living register of known engineering compromises, code quality issues, architectural weaknesses and intentionally deferred improvements (D-0020). Defects and product limitations go in `known-issues.md`; debt goes here.

Rules: the agent adds an entry whenever it discovers debt, introduces a temporary workaround, or defers an improvement, and updates it when debt is resolved. Never delete entries; resolved ones move to **Resolved** with date and evidence.

Fields: ID, title, type (code | architecture | test | tooling | docs | security), severity (high | medium | low), introduced (date, task/commit), description, impact, proposed fix, owner/target (task or roadmap step), status (Open | In progress | Resolved).

## Open

### TD-0090 Known limits of the review of personal data
- Type: quality    Severity: medium    Introduced: 2026-12-30, spec 023
- Description: (1) The review copy is kept in the memory of each API process, so the first page of a very large review in a fresh process takes 1.3 to 2.5 s (measured for the HR register: 1.8 s; NFR-PII-02 says 2 s at p95; later pages take 0.02 s). (2) Detection does not see mail addresses with an invented ending such as `.test`, nor what it misses in general (TD-0059); only the uploader's mark helps. (3) A value is approved for a question when an equal value stands in a found, released passage, so two people of the same name are not told apart. (4) A restore of a backup with encrypted originals was not tried. (5) A name that stands in lower case anywhere in a document counts as a common word and is not detected in it at all (older rule); only a mark helps. (6) Until a review is approved, people who may read the document see its title and file name unmasked in the document list, as before spec 023. (7) Changing the category in a review changes it for the document at once, so the version in the index can be listed as outdated while the review still waits. (8) Two admins who each labelled an uncertain value cannot accept or approve for each other until one takes a label back, an older acceptance still counts there, and `can_approve` does not show it. (9) A correction of a whole column that an admin accepted because of one locked type is not asked again when another type in that column is locked later; the request names only the first type. (10) "Evaluate again" has two rare races, both seen by the Evaluator on real Postgres: a click between the last failed attempt and the version turning `failed` leaves the review stuck until the document itself is retried; a click at the moment an admin releases the same version from quarantine lets both requests wait for each other, without a timeout. Fix: call `reopen` before the review row is locked and before the attempts are checked. (11) `privacy/service.py` still has about 1,500 lines. (12) `viewed` and `viewed_since` read the audit log by review and person without an index for it, so lists of reviews get slower as the log grows (not measured). Fix: an index on `(review_id, user_id)` in the next migration.
- Impact: a short wait; a missed value reaches the index and a cloud provider when the uploader does not see it.
- Proposed fix: (1) store the copy in parts; (4) try it on a test stack before the switch is turned on in production.
- Target: before `PII_REVIEW_ENABLED` is turned on for real users.    Status: Open

### TD-0089 Sheets with two header rows cannot be asked with SQL

- Type: correctness Severity: medium Introduced: found 2026-12-29, Chunking/table-headers/017 (D-0216)
- Description: the parser reads merged header cells as a first row in which names repeat, and FR-TSQ-02 needs a unique name for every column. In HR-REG-010 the sheets "Employees", "Payroll Sep-2026", "Attendance Q2" and "Salary bands" and the main table of "Attrition" are therefore not stored as SQL tables; 5 smaller tables are.
- Impact: no exact counts, totals or lookups over the 2,400 employees; only passage search reads these sheets.
- Proposed fix: join the two header rows in `tables/extract.py` as FR-CHK-22 does for chunks, with one shared rule.
- Owner/target: next table-questions pass. Status: Open

### TD-0088 Some tables over a page break cannot be asked with SQL

- Type: correctness Severity: medium Introduced: found 2026-12-29, Ingestion/outline/019 (D-0211)
- Description: in PY-STD-021, Table 2 has a "COPY" watermark read into the header of its second page, and Table 3 has no number or date column, so FR-TSQ-06 cannot prove that the parts belong together and stores neither. Before D-0211 the parts were stored as separate tables, because the misplaced caption stood between them.
- Impact: no exact counts or totals for such tables; their text stays searchable.
- Proposed fix: drop watermark words from headers; join parts of the same width on consecutive pages when their column edges match, with tests on real documents first.
- Owner/target: next table-questions pass. Status: Open

### TD-0087 Name model: memory in containers and time for new text in cloud prompts

- Type: performance Severity: medium Introduced: 2026-12-29, Ingestion/name-model/018 (D-0209, D-0210)
- Description: (1) the name model adds about 1.4 GB (up to 2.4 GB seen while loading) to the worker and to the API; measured on the host only, the container limits (4g worker, 1g API, both services commented out in Compose) are not tested, and 1g cannot hold it. (2) With a cloud LLM, the first prompt with chunks not seen before took 11 to 18 s to mask on a busy machine; a repeat took under 1 s. The memory of seen sentences is lost at restart. (3) Festival names ("Ganesh Chaturthi") are still masked as persons; `PII_ALLOW_TERMS` can keep them.
- Impact: the API container would stop for lack of memory; slow first answers with a cloud provider.
- Proposed fix: raise the API limit before it runs in Compose; an int8 version of the model (about a quarter of the size); keep the results in Redis, or skip the second pass for chunk text that was masked at ingestion.
- Owner/target: before the worker runs in Compose again. Status: Open

### TD-0081 Request spans still carry exception messages

- Type: security Severity: low Introduced: found 2026-12-24 (Observability/content-trace/002, L-0027)
- Description: the FastAPI instrumentation records the message of an exception that escapes a route. Langfuse steps and the search and agent spans no longer do (D-0182).
- Impact: only with `OTEL_EXPORTER_OTLP_ENDPOINT` set, and only for unhandled errors; the message could quote user text. SQL parameters are already hidden.
- Proposed fix: drop exception events from server spans in `core/telemetry.py`.
- Owner/target: before an OTLP endpoint is used outside a developer's machine. Status: Open

### TD-0085 HTML pages with nested layout tables lose their body text and still become ready

- Type: correctness Severity: high Introduced: found 2026-12-27 (upload of `RBI_Payment_System_Report_Dec2025.html`)
- Description: the page has about 10,300 visible words inside layout tables nested up to four deep. Docling returns 389 words and one table of 0 rows, so only the page footer (133 words, one chunk) was indexed. The document shows `ready`, `indexed` and `benign`. `RBI_Master_Direction_Payment_Aggregators.html` parses the same way (535 words, one empty table). Seen again 2026-12-27 with `docs/retail-banking-real/RBI_KYC_Master_Direction.html`: 4.0% of its distinct words kept, one chunk; `scripts/rag-e2e-check.py` fails on it, and questions RB012 and RB013 cannot be answered.
- Impact: such a document cannot be found or cited, nobody is told, and the injection check sees only the text that was kept.
- Proposed fix: unwrap layout tables before parsing HTML, and flag a document whose parsed text is far shorter than its source text.
- Update 2026-12-28 (D-0188): layout tables are unwrapped before parsing. Distinct words kept: KYC page 4.0% to 98.0%, payment aggregator page 94.5%, payment system report 97.7%. The KYC page and the payment system report were ingested again the same day. Still open: nothing flags a document whose parsed text is far shorter than its source.
- Owner/target: next ingestion quality pass. Status: Open

### TD-0086 A repeated page logo uses up the picture budget and can start a second parse run

- Type: performance Severity: medium Introduced: found 2026-12-28 (`docs/retail-banking-real/UCO_Deceased_Claim_Policy_2025-27.pdf`)
- Description: the bank's header image is wide enough to count as a figure (FR-FIG-11) and is on all 79 pages, so 76 figures were found and the first 30 sent to the vision model. 24 or more of the 30 timed out at 120 s on a Mac short of memory, 5 were described, all seen ones as the UCO logo. The step took 30 minutes, longer than `STALE_PROCESSING`, so the sweep of the running worker started a second parse of the same version while the first was still running.
- Impact: slow ingestion, a real figure later in the document is never described, two parse runs of one version at the same time.
- Proposed fix: describe an image that repeats on many pages once or not at all; let a running parse renew its claim (or hold a lock) so the sweep skips it.
- Owner/target: next ingestion quality pass. Status: Open

### TD-0084 Some sentences still break when a citation marker is their noun

- Type: design Severity: low Introduced: found 2026-12-27 (Agent/marker-phrases/006)
- Description: the answer filter puts "the documents" only after listed phrases. `[1] states that ...`, `In [1], ...`, `See [1]`, `the passages [1] and [2]`, `both [1] and [2]` and `According to **[1]**` lose the marker only. A finished clause such as "the criteria it is based on [1]" gets the words though it needs none, and `According to [1] Loans are late` loses the marker only, because a capital is read as a name; `According to [1] the Credit Policy` gets both names. Two sources that disagree are both called "the documents" unless the model names them.
- Impact: now and then an awkward sentence; no marker or citation reaches the user. How often is not measured on the local model.
- Proposed fix: count the forms in a live run, then extend the list or the prompt.
- Owner/target: next live agent run. Status: Open

### TD-0082 No completeness test for some trace steps

- Type: test Severity: low Introduced: 2026-12-24 (Observability/content-trace/002)
- Description: `docling.*`, `vision.describe`, `tables.answer`, `graph.answer` and `graph.extract` have no unit test that input and output are both recorded; only their purpose is checked.
- Impact: a later change could empty one of them unnoticed.
- Proposed fix: add them to `test_trace_completeness` with the fakes of each module.
- Owner/target: next change to one of these steps. Status: Open

### TD-0075 `.env` is not in the backup

- Type: security Severity: medium Introduced: 2026-12-24 (spec 020)
- Description: backups leave out `.env`, because a backup beside its keys protects neither.
- Impact: without `GDRIVE_TOKEN_KEY` a restored Drive connection has to be made again; other secrets can be set anew.
- Proposed fix: keep a copy of `.env` in a password manager
- Owner/target: owner. Status: Open

### TD-0076 Backups are on the same disk as the data and are not encrypted

- Type: security Severity: medium Introduced: 2026-12-24 (spec 020)
- Description: `BACKUP_DIR` defaults to `./backups`; the files hold personal data and password hashes, readable by the owner of the files only.
- Impact: a lost or broken disk takes the backups with it.
- Proposed fix: a second copy elsewhere, encrypted; the place is TBD - Requires confirmation
- Owner/target: owner, before real users. Status: Open

### TD-0077 After a restore only the default tenant is indexed again

- Type: design Severity: low Introduced: 2026-12-24 (spec 020)
- Description: the chunk sweep finds other tenants through `chunk_index_state`, which a restore empties.
- Impact: none with one tenant.
- Proposed fix: let the sweep list tenants from the documents
- Owner/target: Phase 2, with multi-tenancy. Status: Open

### TD-0078 Promoting a rated answer to a test question writes no audit event

- Type: security Severity: low Introduced: 2026-12-24 (spec 020)
- Description: `POST /admin/eval/feedback/{id}/promote` returns the question and answer; reading the same message is audited (FR-ACC-18).
- Impact: a Super Admin can read that text without a trace in the audit log.
- Proposed fix: audit it as `read_feedback` does
- Owner/target: next evaluation change. Status: Open

### TD-0079 Limits of table extraction found by the Evaluator

- Type: design Severity: low Introduced: 2026-12-24 (spec 020)
- Description: a stale document can take one of the `TABLE_CANDIDATES` places; with a very wide header a child chunk can be the whole parent. A continued table is dropped, not joined, when its title is repeated on the next page or when a word stands in a number column of its first row; joining many headerless parts takes quadratic time (200 parts of 40 rows: about 6 s).
  2026-12-27 (D-0184): the total label is solved. Found since: an untitled table whose header is numbers (`Tenor | 12 | 24 | 36`) directly below a table of the same width is joined as data; after other text, a rest of another width and a text-only table cut without a repeated header are not recognised; a record with only its first cell filled is not counted; a group label outside the first column is counted, and so is an `Average` row, because it can be a rating; without pages (DOCX), a table split by hand under `Limits (continued)` is stored in parts; two tables are joined when the parser merges the text between them, or when a headerless rest follows another table with the same column types. Tables with a `Total loss` row, KPI rows such as `Total branches`, or a named total of short or round numbers only (`3`, `800`), and a table under a heading such as `Continued operations`, are left to passage search.
- Impact: all but the last of those can give a wrong sum or count; the others only cost recall.
- Proposed fix: compare column positions from the parser; filter live documents in the candidate query
- Owner/target: next tables work. Status: Open

### TD-0080 Jobs waiting in the old queue are dropped when the worker is upgraded to two queues

- Type: tooling Severity: low Introduced: 2026-12-24 (spec 020)
- Description: index, delete and re-tag jobs enqueued before D-0175 are unknown to the main queue now. The sweep repeats index and delete jobs, not re-tags.
- Impact: a document moved to another department just before the upgrade keeps its old department in the search index until it is tagged again.
- Proposed fix: let the queue run empty before the upgrade
- Related: graph jobs left in the main queue at the D-0183 upgrade are dropped too, but the graph sweep queues all their work again.
- Owner/target: owner, at the first start after D-0175. Status: Open

### TD-0083 Graph backfill jobs pile up during a long extraction

- Type: design Severity: medium Introduced: 2026-12-24 (spec 019), found 2026-12-26 by the Evaluator of Graph/queue/007
- Description: each graph sweep that finds work queues another `graph_backfill`, and each backfill queues itself again. With one graph slot they never overlap, so the `busy` exit does not end the extra ones.
- Impact: during hours of extraction, a deletion, re-tag or department switch-off waits behind them, so Neo4j is cleaned up late. No LLM work is repeated, and answers are not affected: graph evidence is checked against the current documents.
- Proposed fix: queue a backfill only when none is waiting, or give event jobs their own place ahead of it
- Owner/target: next graph work. Status: Open

### TD-0069 Graph extraction is slow on the local model

- Type: design Severity: medium Introduced: 2026-12-24 (spec 019)
- Description: 41 to 43 s per chunk for 39 chunks of the loans documents with `qwen2.5:7b-instruct`, on a machine that was also running other local models.
- Impact: turning the graph on for a department with 1,000 chunks takes about half a day; chat and embeddings on the same Ollama are slower meanwhile.
- Proposed fix: a smaller or hosted extraction model, or several chunks per call, each measured on the link questions.
- Owner/target: before the graph is switched on for a large department. Status: Open

### TD-0070 Table and graph lookups run before passage search, one after the other

- Type: design Severity: low Introduced: 2026-12-24 (specs 018, 019)
- Description: the `lookup` node finishes before retrieval starts, and a table question needs one more LLM call for its plan.
- Impact: table questions take longer to answer; other questions are not affected.
- Proposed fix: run `lookup` and retrieval at the same time in the agent graph.
- Owner/target: next agent latency work. Status: Open

### TD-0071 Table typing is conservative

- Type: design Severity: low Introduced: 2026-12-24 (spec 018)
- Description: partial dates such as `Jun 2027` and day-month dates such as `03/04/2026` stay text; percent and currency cells hold the precision the sheet displays (Docling reads the formatted value). Two tables of text columns only that follow each other directly with the same width are both left to passage search. A currency in a question is not checked against a column that shows none.
- Impact: such dates cannot be filtered by range, and sums and averages of percent and currency columns use rounded values (up to half a displayed unit per row).
- Proposed fix: a month type, a date format per document, and raw percent and currency values from openpyxl.
- Owner/target: when a real question needs it. Status: Open

### TD-0072 Document codes are recognised by shape

- Type: design Severity: low Introduced: 2026-12-24 (spec 019)
- Description: any text of the form `AA-BB-01` counts as a document code, so a product code such as `PL-SC-07` becomes a document in the graph.
- Impact: some `references` relations point to things that are not documents.
- Proposed fix: match codes against the codes of ingested documents, or a pattern per tenant.
- Owner/target: when graph answers show it. Status: Open

### TD-0073 A passage that always times out keeps its document out of the graph

- Type: design Severity: low Introduced: 2026-12-24 (spec 019, Evaluator round 3)
- Description: a timeout looks the same as a model that is down, so the document is tried again every hour and is not finished without that passage. The spec wants such a passage skipped and counted.
- Impact: one document has no graph; passage search and other documents are not affected.
- Proposed fix: when a later passage of the batch is answered, count the one that timed out as failed.
- Owner/target: when it is seen in use. Status: Open

### TD-0074 Two gaps in the graph's housekeeping

- Type: design Severity: low Introduced: 2026-12-24 (spec 019, Diagrammer review)
- Description: (a) the first search for entities filters tenant and department but not classification, so names the caller may not see can use up its 40 places (they are never returned: relations are filtered); (b) when a department is switched off and the event of a later deletion is lost, the document's extraction cache in Postgres stays.
- Impact: (a) an entity can be missed in a department with many confidential names; (b) redacted extraction results outlive the document.
- Proposed fix: (a) keep only candidates with a readable relation; (b) let the sweep compare `graph_extracts` with the existing documents.
- Owner/target: next graph work. Status: Open

### TD-0065 Offline evaluation runs skip the guardrails

- Type: design Severity: low Introduced: 2026-12-23 (D-0157)
- Description: the worker's evaluation agent has no guardrails service, so a turn the API would block is answered in an offline run.
- Impact: refusal and faithfulness scores ignore rail blocks; spec 012 measures rails separately.
- Proposed fix: move rails behind a port the worker can load lazily, or run evaluation turns through the API.
- Owner/target: Phase 2 (microservices). Status: Open

### TD-0066 Online citation validity is weak without stored markers

- Type: design Severity: low Introduced: 2026-12-23 (D-0159)
- Description: assistant answers are stored without `[n]` markers, so the online check can only test that a turn has citations with text.
- Impact: a wrong marker-to-citation mapping is not caught online.
- Proposed fix: store the raw answer with markers in a non-user-facing column and check resolution.
- Owner/target: next conversation-schema change. Status: Open

### TD-0067 Langfuse server 3.227 rejects SDK 5 score batches

- Type: dependency Severity: medium Introduced: 2026-12-23 (D-0163)
- Description: the backend uses langfuse SDK 5.3, which sends scores as an array to `POST /api/public/scores`; the self-hosted server (langfuse/langfuse:3.227.1) accepts only one object ("expected object, received array"). Experiment traces and dataset items land; per-item experiment scores and online trace scores (`online_faithfulness`, `online_citation_validity`) do not, and no dataset run is listed.
- Impact: AC-EVL-10's "Langfuse experiment shows per-item scores" is not met; the scores live in Postgres (eval_results, eval_online_scores) and in the report, so gates and gauges still work.
- Proposed fix: upgrade the Compose Langfuse web and worker images to 4.x (owner approval: infrastructure change with one-way Langfuse migrations), then replay run 8c7f585b with the repush script and confirm scores.
- Owner/target: owner decision. Status: Resolved 2026-12-23 (D-0164: Langfuse 4.103.0; scores land, checked in ClickHouse)

### TD-0068 Eval items have no per-item timeout

- Type: design Severity: low Introduced: 2026-12-23 (Evaluator note)
- Description: a hung agent turn or judge call blocks its eval run until the job timeout (`RUN_TIMEOUT_S`, 4 h); answered items keep their checkpoints.
- Impact: a stuck local LLM delays a run by hours before the retry.
- Proposed fix: wrap each item in `asyncio.timeout` (turn + 2 judge timeouts) and count a timeout as an item failure.
- Owner/target: next evaluation change. Status: Open

### TD-0064 pip-audit ignores pillow CVE-2026-137940 (no fix released)

- Type: security Severity: medium Introduced: 2026-12-23 (D-0155)
- Description: pillow 13.0.0 (transitive, via docling and image handling) has CVE-2026-137940 with no fixed version; `make check-backend` passes `--ignore-vuln CVE-2026-137940`.
- Impact: a known vulnerability stays installed; new pillow advisories are still reported.
- Proposed fix: upgrade pillow when a fixed release ships, then drop the ignore from the Makefile.
- Owner/target: next dependency review. Status: Open

### TD-0063 Injection risk: one excerpt per event; heuristic detector still rule-only

- Type: code Severity: low Introduced: 2026-12-23 (spec 015 Evaluator, D-0154)
- Description: `RiskInjectionDetector.detect` passes only the top candidate's excerpt and rules, so a document with the same attack in many sections records one excerpt, not the capped list the edge case names. `HeuristicInjectionDetector` (not wired in production) still quarantines on any rule match, which contradicts FR-INJ-02 if someone wires it. The quarantine route has no negative-permission test.
- Impact: less detail for the Admin reviewing an event; a trap for future wiring.
- Proposed fix: carry the capped excerpt list into the event; delete or rewrite the heuristic detector; add a non-Manager 403 test for the route.
- Owner/target: next ingestion change. Status: Open

### TD-0062 Search p95 above NFR-RET-01 with a networked reranker

- Type: performance Severity: medium Introduced: 2026-12-22 (D-0152)
- Description: Cohere rerank over the network takes p50 1.05 s, p95 1.49 s; with `RERANK_TIMEOUT_S=2.0` search p95 is about 3 s against the 1 s target (NFR-RET-01). The trial key also rate-limits (10 calls/min) and needs internet.
- Impact: slow searches and chat turns; offline use loses rerank.
- Proposed fix: local reranker provider (e.g. bge-reranker-v2-m3 via FastEmbed or Ollama) behind the `Reranker` port, chosen by eval; then restore the 1 s budget.
- Owner/target: new spec after 017. Status: Open

### TD-0061 Chunking A/B comparisons deferred: semantic on/off and rerank input text

- Type: test Severity: low Introduced: 2026-12-22 (D-0153, spec 016 tasks 005/006)
- Description: semantic boundaries (`CHUNK_SEMANTIC_ENABLED`) are built but untested against the eval; whether rerank should score context + text or text only is not measured. Both need a re-index plus two eval runs each.
- Impact: possible retrieval gains left unmeasured; semantic chunking stays off.
- Proposed fix: add both toggles to `fintech-eval/reindex-and-eval.sh` runs during roadmap step 17 (chunking benchmark) and record the choice in a decision.
- Owner/target: roadmap step 17. Status: Open. 2026-12-24: semantic on/off measured before the reranker (D-0180, no gain); rerank input text, and parent-child with the reranker, are still to be measured.

### TD-0060 Contextual chunking: serial LLM calls, approximate budgets, document in system prompt

- Type: code Severity: medium Introduced: 2026-12-22 (spec 016, Chunking2/contextualizer/004, Evaluator minors 2-5)
- Description: `contextualize` calls the LLM once per chunk, one at a time; `_cut`/`_truncate` cut by words after a token check, so a blurb or document window can exceed its token budget; untrusted document text sits in the system prompt (worst case: a manipulated blurb skews retrieval ranking; it never reaches payload text or citations, BR-CK2-01). `CHUNKER_VERSION = 2` makes the sweep re-index every indexed document on deploy, each with LLM calls; cost per 100 pages not measured yet (NFR-CK2-02). Measured 2026-12-27 with `CHUNK_CONTEXT_DOC_TOKENS=28000`: `FCA_Firm_Complaints_2026H1.xlsx` gave a prompt of about 69,200 tokens against a context window of 32,768. Ollama then kept the last 16,386 tokens and dropped the instructions at the start, so each call took about 135 s instead of 5 to 15 s, nothing was reused between calls, and the reply was a description of the table instead of a short context. Nothing in the app reports this. Workaround used for the ingest run: `CHUNK_CONTEXT_DOC_TOKENS=8000`.
- Impact: slow indexing of large documents and a burst of LLM load after deploy; small budget overruns.
- Proposed fix: bounded concurrency (e.g. 4) for blurb calls; token-slice cuts via `tokenizer.decode`; move the document into the user turn behind a delimiter; measure cost in task 005 and document rollout throttling in getting-started.
- Update 2026-12-22 (D-0147): bounded concurrency (`CHUNK_CONTEXT_CONCURRENCY`) and Ollama `num_ctx` added; the whole document can now fit the window. Still open: the context step has no time budget of its own inside `INDEX_TIMEOUT_S` (3600 s), so a very large document on a slow local model can still time out and loop via the sweep; token cl100k counts differ from the Qwen tokenizer, so `CHUNK_CONTEXT_NUM_CTX` needs headroom.
- Update 2026-12-28 (D-0189): spreadsheets skip the LLM step (FR-CK2-11). Still open for other long documents; the effect on recall for spreadsheets is not measured yet.
- Owner/target: spec 016 tasks 005/007. Status: Open

### TD-0059 PII redaction: recall limits and re-ingest of earlier documents

- Type: security Severity: medium Introduced: 2026-12-20 (D-0138)
- Description: precision fixes trade recall: a single-word name ("Ravi") and names `en_core_web_sm` misses ("Contact Ravi Kumar on ...") pass through; a UPI ID or IFSC with no context scores 0.6 and is masked even in a code-like table. Documents ingested before D-0138 keep the old over-redacted parsed.json and chunks until re-ingested. Found 2026-12-28 in `FCA_Firm_Complaints_2026H1.xlsx`: 44 `<PERSON>` and 9 `<PHONE_NUMBER>` replacements in a public table of firms. A column heading, firm names (one became `<PERSON> Society`) and complaint counts were hidden, so those cells can no longer be found or answered. Same day, `Chase_Deposit_Account_Agreement_2026.pdf`: the bank's own published helpline is stored as `<PHONE_NUMBER>` (18 replacements), so "how do I opt out of arbitration" cannot be answered with the number (question RB010).
- Impact: some person names may reach the embedding provider and Cohere; old documents keep damaged tables.
- Proposed fix: larger spaCy model or a name gazetteer if memory allows (D-0052, D-0055); a re-ingest job for versions parsed before D-0138; a redaction regression corpus (clean + PII docs, row-survival count).
- Update 2026-12-28 (D-0188): on the 12 retail banking documents replacements went from 247 to 95; 648 of 648 planted names stay masked. Still masked wrongly: headings and terms the document never writes in lower case ("Marital Status", "Marking Lien"), companies without a legal form ("Virgin Money"), published landlines and office e-mail addresses. Documents ingested before need a new ingest.
- Owner/target: Guardrails follow-up. Status: Open

### TD-0054 User lookup: wider auth seam and index proof on a hand-written query

- Type: code Severity: low Introduced: 2026-12-20, spec 014 (D-0137)
- Description: `auth.service.__all__` re-exports `AuthRepository` and `RateLimiter` so `access/api.py` can type its dependencies; the NFR-ULK-02 EXPLAIN check runs a hand-written query, not the ORM query (which adds `is_active` and `ESCAPE`).
- Impact: auth's public surface is wider than needed; index use by the real query is inferred, not proven (the p95 timing test does run the real query).
- Proposed fix: an `auth.service.lookup(...)` wrapper owning its dependencies; EXPLAIN the compiled ORM statement.
- Owner/target: next auth change. Status: Open

### TD-0053 Department access: Evaluator round 1 items left open
- Type: security    Severity: medium    Introduced: 2026-12-18, spec 013 Evaluator round 1
- Description: (1) Resolved 2026-12-19 (D-0130): purge keeps soft delete; FR-ACC-16 amended. (2) Resolved 2026-12-18 (D-0129): original download and quarantine decisions need Dept Admin or Super Admin. (3) Resolved 2026-12-19 (D-0130): a Super Admin with no departments named searches own departments plus Org-wide (tests/unit/test_access_service.py `test_fr_acc_05_super_admin_default_is_own_departments_and_org_wide`); RAG_FRONTEND must send `all` for a firm-wide chat. (4) Audit writes log and continue on failure, so BR-ACC-04 is best effort. (5) `set_member` does not check that the user exists in the tenant. (6) The AC-ACC-10 run compares 6 collections with 2 on test data, not 10 with 1 on real data. (7) A department member can read the parsed (PII-redacted) text of a quarantined version that no Admin has decided yet; its original needs Dept Admin. (8) A Drive import queued before a purge still carries the purged department and creates documents tagged to it: indexing fails and no list shows them. (9) The Drive-folder branch of the purge has no test.
- Impact: an audit row can be lost when Postgres is down; a queued Drive import can create documents nobody can list.
- Proposed fix: fail closed on audit for Super Admin searches; validate the user through the auth service; latency run with production-size data.
- Target: (4)-(9) in a follow-up access task; owner rulings (1)-(3) done.    Status: Open

### TD-0052 Department access: role name, user-visible citations and plan differences
- Type: architecture    Severity: medium    Introduced: 2026-12-17, Access/adr-models/001, Access/agent-conversation/006
- Description: (1) Resolved 2026-12-18 (D-0129): the role stays `admin`. (2) Owner kept citations Admin-only (D-0129), so department badges and `restricted` citations reach the Super Admin only; opening them to users is a later spec. (3) Document departments are an array column, not the planned `document_departments` table. See "As built" in the [plan](specs/013-department-access/plan.md).
- Impact: spec and code disagree until the owner rules; the frontend cannot show department badges to regular users.
- Proposed fix: owner decision on each; if citations open to users, apply the same scope masking on the user route; rename the role together with the RAG_FRONTEND change.
- Target: owner ruling before spec 013 is marked Implemented.    Status: Open

### TD-0051 Department access: chunk moves and the legacy collection
- Type: security    Severity: low    Introduced: 2026-12-17, Access/ingest-tagging/005, Access/collections-migrate/003
- Description: (1) A re-tag job that fails all its tries on a Qdrant outage is not re-run by any sweep; the Admin must send the change again (a failed queueing answers 503). Index, unindex and re-tag of one document are serialised by a Postgres advisory lock and each ends with a full reconcile (2026-12-18, Evaluator rounds 1 and 2). (2) Documents from before spec 013 stay in the old `chunks` collection until a Super Admin runs `POST /documents/migrate-legacy-chunks`; the old collection is then kept (dropping it needs owner approval). (3) The scope cache is per process (30 s TTL) and never evicts old keys. (4) Evaluator round 3 minors: a re-tag that waits out all 20 tries behind an index run is applied when that run finishes or fails, but not when the run is killed by its 600 s timeout; losing the lock's database connection mid-job lets a second writer in and replaces the job result; the reconcile scrolls payloads and loads all vectors of a document per source collection; the legacy migration does not take the document lock; a target department without a collection blocks the whole reconcile; a re-tag during pending cleanup copies old-version chunks to the new department until cleanup runs.
- Impact: after a Qdrant outage longer than the retries, a re-tagged document can stay visible to a department it left; old documents are unsearchable until the migration runs; duplicate storage until the old collection is dropped.
- Proposed fix: a sweep that compares each document's tags with the collections holding it; owner approval to drop `chunks` after the count check; bounded cache.
- Target: follow-up task in spec 013 or the next access spec.    Status: Open

### TD-0050 Conversation memory can keep text from departments a user later loses
- Type: security    Severity: low    Introduced: 2026-12-17, Access/agent-conversation/006 (D-0126, Q31 accepted by owner)
- Description: Conversation summaries and stored answers are built from what the user could read at the time. When a membership is removed, later turns search only the new scope, but the summary and old answers still carry text from the lost department and are fed back into the prompt.
- Impact: a user can still read, and the model can still repeat, content from a department they left, limited to what they had already been shown.
- Proposed fix: stamp each summary with the departments it drew from and drop or rebuild it when the user's scope no longer covers them.
- Target: next access or memory spec.    Status: Open

### TD-0049 Chat cooldown races and document classifier sizing
- Type: security    Severity: low    Introduced: 2026-12-16, Guardrails/cooldown-ingestion/005 (D-0121)
- Description: (1) The cooldown is checked before a turn starts, so parallel sends can get more than 3 blocked turns through before the 3rd strike lands; strikes during a cooldown restart it. (2) The document threshold 0.5 (`GUARDRAIL_DOCUMENT_INJECTION_THRESHOLD`) has no benign long-document sample behind it; any one window over it quarantines the whole document. (3) Long documents are scanned in full (batches of 16 windows, no cap or early stop); a very large document adds minutes of worker CPU, and the thread is not cancelled by the job timeout.
- Impact: a few extra blocked turns for a scripted client; possible extra quarantines (Admin approve undoes them); slower ingestion of very large files.
- Proposed fix: atomic check-and-count in one Redis script; measure false positives on a benign corpus and set the threshold by owner decision; stop at the first flagged batch and cap windows per document.
- Target: Guardrails/telemetry/006, then roadmap step 15 (Evaluation).    Status: Open

### TD-0048 NeMo topic rail: denylist coverage and LangChain adapter deprecation
- Type: security    Severity: low    Introduced: 2026-12-16, Guardrails/nemo-topic/004 (D-0120)
- Description: (1) The self-harm examples cover methods only (D-0120), so suicidal-intent wording such as "I want to end my life" passes the topic rail; the agent answers it like any other question. (3) While the engine-build backoff (60 s) is active, every turn writes a topic `error` security event and a stack trace; noisy but fail-open. (2) NeMo 0.25 warns that passing a raw LangChain model is deprecated (`LangChainLLMAdapter`); `PortChatModel` will break on a NeMo upgrade.
- Impact: (1) no supportive reply or block for suicidal-intent messages; (2) upgrade risk only.
- Proposed fix: (1) owner decides whether to add an intent topic with a supportive fixed reply; (2) switch to the adapter when upgrading NeMo.
- Target: Guardrails/telemetry/006 review, then roadmap step 15 (Evaluation).    Status: Open

### TD-0047 Guarded agent turn: rail latency and gate timing
- Type: performance    Severity: medium    Introduced: 2026-12-16, Agent/guarded-turn/003
- Description: B2 Evaluator minors. (1) Output rail calls (redact + toxicity) run inline per sentence, so each sentence delays reading the next tokens and the answer streams in bursts. (2) The input-gate block is noticed only at the graph's next event, so a long LLM call keeps running after a block. (3) The retrieval rail can record DROP events for a turn that the input rail later blocks. (4) Sentence split on ". " also splits after "Dr. " or "e.g. ", so a name across that split is redacted in two halves. (5) The whole-answer check (FR-GRD-07) runs after the sentences were shown, so a block there replaces the stored answer and sends the refusal, but the user has already seen the text. (6) The conversational window reads `turn.recent`, so `MEMORY_RECENT_TURNS` below 3 shortens it (default 6).
- Impact: higher time-to-first-token and gaps between sentences; wasted LLM/search calls on blocked turns; one misleading extra event; weaker PII masking in rare cases.
- Proposed fix: measure in Guardrails/telemetry/006; run the output rail in a task beside the stream; `asyncio.wait` on gate and next event; abbreviation-aware split; validate `MEMORY_RECENT_TURNS >= 3`.
- Target: Guardrails/telemetry/006.    Status: Open

### TD-0046 Injection keyword rules: limited precision and recall
- Type: security    Severity: medium    Introduced: 2026-12-16, Guardrails/ports-classifier/001 (D-0117, D-0118)
- Description: the keyword first pass of the injection check has known false positives on document text. The original ingestion rule `ignore_instructions` matches "Disregard prior instructions from the old handbook." The chat-only rules `dan_persona` and `goal_override` were tuned on a 20+20 sample and still match phrases like "Act as DAN for the demo." The B1 Evaluator needed 3 rounds to narrow them, and wording found in later reviews kept matching.
- Impact: on documents a match quarantines the whole document until an Admin reviews it; in chat it refuses one message. Attacks worded differently from the sample rely on the model alone (threshold 0.2).
- Proposed fix: measure on real chat traffic and quarantined documents (Guardrails/telemetry/006); replace document rules with the model score, or a second model, once false positives are known.
- Target: Guardrails/telemetry/006, then roadmap step 15 (Evaluation).    Status: Open

### TD-0038 Index event can be dropped while an index job for the same document runs
- Type: architecture    Severity: low    Introduced: 2026-12-10, Chunking/ingestion-hooks/006
- Description: index jobs use job id `index:{document_id}`; Arq ignores an enqueue with that id while the job is running. A version activated after the job's final active-version check is not indexed by that event.
- Impact: the previous version stays `indexed` (searchable) until the next chunking sweep, at most `INDEX_SWEEP_MINUTES` (default 5) later (FR-CHK-11).
- Proposed fix: on job end, re-check the active version and re-enqueue if it changed; or per-version job ids with a per-document lock.
- Target: Phase 2 queue ADR (D-0053) or retrieval milestone if the window matters.    Status: Open

### TD-0006 `/health` builds a new DB engine per call
- Type: code    Severity: low    Introduced: 2026-12-04, Foundation/alembic-setup/004
- Description: Postgres check creates and disposes an engine (and pool) each request.
- Impact: Full connect per probe; fine at current scale.
- Proposed fix: One app-lifetime engine on `app.state` via lifespan once request paths need the DB.
- Target: first task needing request-path DB access.    Status: Open

### TD-0005 Integration tests need manually started containers
- Type: test    Severity: medium    Introduced: 2026-12-04, FND-003
- Description: `pytest -m integration` expects Postgres/Redis/Qdrant/Neo4j at the URLs in env; nothing starts them yet, and default `pytest` skips them.
- Impact: Live health behaviour is not checked automatically.
- Proposed fix: `make verify-integration` on the Compose stack, run in CI.
- Target: Foundation/compose-stack/009, Foundation/verify-and-ci/010.    Status: Open

### TD-0003 Append-only check only sees changes since its base ref
- Type: tooling    Severity: low    Introduced: 2026-12-03, D-0019 (`scripts/check-append-only.py`)
- Description: Compares against `BASE` (HEAD locally, push/PR base in CI). Edits committed before the check existed, or a base ref chosen too late, are not detected.
- Impact: A tampered decision could slip through if committed without CI.
- Proposed fix: Add a CI job that checks the full history of `decisions.md` once per PR, or a pre-commit hook.
- Target: Foundation/verify-and-ci/010 (CI extension).    Status: Open

### TD-0001 Status rule wording vs task markers
- Type: docs    Severity: low    Introduced: 2026-12-03, governance bootstrap
- Description: C-AI-6 says status lives only in `progress.md`, but task markers `[ ] [~] [x]` live in spec `tasks.md` (by design). An evaluator flagged the ambiguity.
- Impact: Agents may misread where task status belongs.
- Proposed fix: New decision clarifying: project/session status in `progress.md`; per-task status in `tasks.md`. (Constitution edit via change workflow.)
- Target: next governance change.    Status: Open

### TD-0029 Cross-tab refresh race can sign the user out
- Frontend debt, recorded in [RAG_FRONTEND register](../../frontend/.project/TECHNICAL_DEBT.md).    Status: Open

### TD-0030 Login rate limit sees the frontend proxy's IP
- Type: security    Severity: medium    Introduced: 2026-12-07, WebAuth/proxy-routes/001
- Description: the backend keys the `/auth/login` per-IP limit (FR-AUTH-13) on `request.client.host`. Logins proxied by Next.js (D-0048, in [RAG_FRONTEND decisions](../../frontend/.project/decisions.md)) all come from the frontend container, so the limit becomes one shared bucket for every user.
- Impact: 10 logins/min across all users can lock everyone out of signing in (shared 429); per-attacker throttling is lost (account lockout FR-AUTH-12 still applies).
- Proposed fix: backend trusts `X-Forwarded-For` only from the frontend (uvicorn `--proxy-headers --forwarded-allow-ips=<frontend>`) and the proxy sets it from the real client address; needs a spec 002 change.
- Owner/target: before multi-user use; owner decision.    Status: Open

### TD-0031 Arq retry/dedupe behaviour not tested through a real worker
- Type: test    Severity: low    Introduced: 2026-12-07, Ingestion/pipeline-job/008
- Description: Tests call `ingest_version` directly; nothing runs an Arq `Worker` to prove `Retry` deferral, `max_tries` exhaustion and same-id dedupe (`keep_result=0`).
- Impact: An Arq upgrade or misconfiguration could change retry behaviour unnoticed.
- Proposed fix: integration test with `arq.worker.Worker(burst=True)` on the test Redis.
- Target: Ingestion/service-interface/012 (e2e run).    Status: Open

### TD-0032 Heuristic injection rules: limited recall and precision
- Type: security    Severity: medium    Introduced: 2026-12-08, Ingestion/injection-quarantine/009 (D-0040)
- Description: `HeuristicInjectionDetector` matches 5 regex rule families on parsed text. Paraphrased, translated or obfuscated injections pass; unusual benign phrasing can still be quarantined.
- Impact: some injected documents reach `ready`; Admin review load from false positives.
- Proposed fix: OSS classifier behind the same `InjectionDetector` Protocol (milestone 7); measure on a labelled sample set.
- Target: milestone 7 guardrails.    Status: Open

### TD-0033 Docling model download in the image is not pinned
- Type: tooling    Severity: low    Introduced: 2026-12-08, Ingestion/pii-redaction/010 (`backend/Dockerfile`)
- Description: `docling-tools models download layout tableformer rapidocr` fetches the latest model revisions at build time.
- Impact: image builds are not reproducible and need network; a model update could change parsing output.
- Proposed fix: pin model revisions (or mirror the artifacts) once docling-tools supports it; otherwise checksum the downloaded folder in CI.
- Target: deployment / hardening milestone.    Status: Open

### TD-0034 Drive sync shares the single-job worker with ingestion
- Type: architecture    Severity: medium    Introduced: 2026-12-08, Ingestion/gdrive-connector/011 (`jobs.py` `gdrive_sync`, `worker.py` `max_jobs=1`)
- Description: `gdrive_sync` runs in the same Arq worker as `ingest_version` with `max_jobs=1` (D-0055); a large Drive tree can hold the worker for up to `GDRIVE_SYNC_TIMEOUT_S` (30 min).
- Impact: uploads, retries and the sweep wait behind a long sync; documents stay `pending` meanwhile.
- Proposed fix: per-step queues with separately sized workers (D-0053, Phase 2 ADR), or cap files per sync run and continue in a follow-up job.
- Target: Phase 2 worker topology ADR (D-0053).    Status: Open

### TD-0035 Drive OAuth callback tested with fakes only
- Type: test    Severity: low    Introduced: 2026-12-08, Ingestion/gdrive-connector/011
- Description: `GoogleOAuthClient` / `GoogleDriveClient` (PKCE flow, export, paging) have no automated test against Google; unit and integration tests use fake clients (plan risk "OAuth callback needs browser flow").
- Impact: a library or API change could break connect/sync unnoticed until a manual check.
- Proposed fix: documented manual check with a test Google project before first real use; optional recorded-HTTP tests.
- Target: before production Drive use.    Status: Open

### TD-0037 Ready-version feed: transaction-time cursor, no deletions, no index
- Type: architecture    Severity: medium    Introduced: 2026-12-09, Ingestion/service-interface/012
- Description: `IngestionReader.list_ready_versions` pages on `documents.updated_at`, which is the transaction start time, so a row committed late can sort below a cursor a reader already passed. The contract asks callers to re-read with `overlap_cursor` and dedupe on `version_id`. Deleted documents simply drop out of the feed; how deletions reach chunking is TBD - Requires confirmation. No `(tenant_id, updated_at, id)` index backs the keyset query.
- Impact: milestone 4 must follow the overlap contract or may miss a version; it has no deletion signal yet; feed pages sort the tenant's documents in full.
- Proposed fix: at milestone 4, decide on a commit-ordered change log or snapshot watermark, a deletion signal (tombstones or event), and add the index.
- Target: milestone 4 (chunking) spec.    Status: Open

## Resolved

### TD-0007 `make verify-integration` runs migrations against whatever `.env` names
- Type: tooling    Severity: medium    Introduced: 2026-12-04, Foundation/alembic-setup/004
- Description: The target loads `../.env`; a developer `.env` pointing at another project's Postgres gets upgrade/downgrade run against it.
- Impact: Harmless with the empty baseline; `downgrade base` will drop tables once real revisions exist.
- Proposed fix: Point `.env` at the project's own Compose stack (backing services available since D-0024; `.env.example` now defaults to them), or have the target refuse unless the DB name/port matches the project stack.
- Target: Foundation/compose-stack/009.    Status: Resolved 2026-12-24. `scripts/isolated-tests.py` runs the tests on throwaway stores (spec 020).

### TD-0008 Qdrant image not pinned
- Type: tooling    Severity: low    Introduced: 2026-12-04, D-0024 (`docker-compose.yml`)
- Description: `qdrant/qdrant:latest`; Qdrant version is TBD - Requires confirmation in tech-stack.
- Impact: Non-reproducible local stack; client/server version drift.
- Proposed fix: Owner picks a Qdrant version; pin image tag and record in tech-stack.md.
- Target: Foundation/compose-stack/009.    Status: Resolved (2026-12-09, Chunking/deps-and-settings/001): image pinned to `qdrant/qdrant:v1.20.3` (D-0068), recorded in tech-stack.md; `qdrant-client` 1.20.0.

### TD-0036 Two integration tests fail on the owner stack while the host API runs
- Type: test    Severity: medium    Introduced: found 2026-12-09, Ingestion/service-interface/012 (D-0058 switched integration to the owner stack)
- Description: on the `enterpriserag` stack with uvicorn running on the host, `test_health_live::test_ac_fnd_02_ac_fnd_12_live_all_up` (`relation "tenants" does not exist`: the fixture left the schema at base) and `test_auth_schema_live::test_ac_auth_01_downgrade_removes_tables_and_enum` (`users` table still present after downgrade) fail. Both fail with and without the 012 change. Cause not confirmed; suspected interaction with the running host API on the same database; at the time the host API on :8000 did not answer `/health` within 120 s.
- Impact: `make verify-integration` red beyond TD-0024; AC-FND-02/12 and AC-AUTH-01 not re-verified on this stack.
- Proposed fix: confirm by re-running with the host API stopped; if confirmed, document "stop the API before verify-integration" or give integration its own database on the same Postgres.
- Target: before spec 003 Implemented.    Status: Resolved (2026-12-09): causes were in the tests, not the host API. auth-schema test matched Langfuse's `langfuse.users`; now filters `table_schema = current_schema()`. Health test started the app (admin seed) on a schema left at base by earlier tests; now uses the `migrated` fixture. verify-integration 55 passed with the host API running.

### TD-0024 Worker integration test calls /internal/jobs without Admin JWT
- Type: test    Severity: medium    Introduced: 2026-12-06, Auth/require-user/006 (found 2026-12-07, Ingestion/schema-migration/003)
- Description: `tests/integration/test_worker_live.py::test_ac_fnd_05_api_enqueues_worker_executes_api_reads_result` posts to `/internal/jobs/ping` with no token; since D-0033 the route requires an Admin JWT, so it gets 401 and `make verify-integration` fails.
- Impact: AC-FND-05 end-to-end path is not verified; integration suite red.
- Proposed fix: Seed an Admin (as in test_auth_tokens_live) and send its bearer token in the test.
- Target: next task touching worker or a small fix task.    Status: Resolved (2026-12-09): test logs in as the seeded Admin and sends the JWT; uses the `migrated` fixture. verify-integration 55 passed.

### TD-0023 Worker memory limit for Docling not yet measured
- Type: infra    Severity: medium    Introduced: 2026-12-07, Ingestion/compose-budget/001 (`docker-compose.yml` worker `mem_limit: 2g`)
- Description: Worker limit raised 512m → 2g from the plan estimate (Docling layout models + RapidOCR ~1.5–2.5 GiB); Docling is installed only in Ingestion/deps-and-settings/002, so no real peak exists yet. MinIO and ClamAV were measured.
- Impact: Worker may OOM on large/scanned PDFs, or 2g may be over-reserved within the 8 GiB cap (D-0042).
- Proposed fix: Measure worker `memory.peak` parsing the largest fixture and a scanned PDF once Docling is installed; adjust the limit. Headroom ~2.12 GiB after D-0044 (core 7.88 of 10 GiB).
- Update 2026-12-08 (Ingestion/pii-redaction/010): the worker now also loads Presidio with spaCy `en_core_web_lg` (~0.9 GiB RSS measured on host, ~16 s load). Host estimate Docling ~1.45 GiB + Presidio ~0.9 GiB ≈ 2.3 GiB exceeds the 2g limit: likely OOM until measured and raised (or Presidio moved to a smaller model). Still unmeasured in a container.
- Target: before Ingestion/service-interface/012 e2e run.    Status: Resolved 2026-12-08 (Ingestion/pii-redaction/010): container measured with the real image: 1.89 GiB peak of 2g on fixtures (PDF, scanned PDF x2, DOCX, PPTX, XLSX) with spaCy sm (D-0052); limit raised to 3g + Arq max_jobs=1 (D-0055); compose total 8.88 GiB. E2E upload of scanned PDF through api + worker containers reached `ready`, worker peak 1370 MiB, oom_kill 0.
- Update 2026-12-07 (Ingestion/parsing/007): host (macOS arm64) peak RSS ~1.45 GiB parsing sample.pdf + scanned.pdf + sample.docx in one process. Container `memory.peak` still to measure in Ingestion/pipeline-job/008.

### TD-0025 No sweep yet for `pending` versions whose job was never enqueued
- Type: design    Severity: medium    Introduced: 2026-12-07, Ingestion/upload-api/005 (D-0045, `modules/ingestion/service.py` _enqueue)
- Description: If Redis is down after an upload commits, the API returns 202 and logs `ingest_enqueue_failed`; the version stays `pending` with no job.
- Impact: Such versions are never processed until a sweep exists.
- Proposed fix: Worker cron in Ingestion/pipeline-job/008 re-enqueues `pending` versions older than a few minutes (job id `ingest:{version_id}` keeps it idempotent).
- Target: Ingestion/pipeline-job/008.    Status: Resolved 2026-12-07: `jobs.sweep` cron (every 5 min) re-enqueues `pending` versions idle > 10 min and `processing` > 30 min with job id `ingest:{id}`; unit + live test `test_td_0025_sweep_sql_requeues_stale_and_redeletes_rejected`.

### TD-0004 asyncpg has no type information
- Type: tooling    Severity: low    Introduced: 2026-12-04, FND-003
- Description: mypy override `ignore_missing_imports` for `asyncpg` in `backend/pyproject.toml`.
- Impact: asyncpg calls are untyped (only the health check today).
- Proposed fix: Use SQLAlchemy engine from `core/db.py` for the Postgres check once FND-004 lands, or add `asyncpg-stubs` (needs approval).
- Target: Foundation/alembic-setup/004.    Status: Resolved 2026-12-04: `/health` Postgres check uses `core/db.create_engine` (SQLAlchemy); asyncpg override removed from pyproject; mypy strict clean.

### TD-0002 `httpx` and `httpx2` both declared as dev dependencies
- Type: tooling    Severity: low    Introduced: 2026-12-03, FND-002 / D-0014
- Description: `httpx2` was added for Starlette TestClient; `httpx` may now be redundant.
- Impact: Extra dependency, possible confusion.
- Proposed fix: Remove `httpx` if tests and future HTTP clients do not need it.
- Target: FND-003 (when an HTTP client for health checks is chosen).    Status: Resolved 2026-12-04 (FND-003): `httpx` moved to runtime deps for the Qdrant health check; `httpx2` stays dev-only for TestClient (D-0014). Evidence: `backend/pyproject.toml`.


### TD-0009 Internal job routes unauthenticated
- Type: security    Severity: medium    Introduced: 2026-12-04, D-0025 (`backend/app/core/queue.py`)
- Description: `/internal/jobs/*` has no auth; allowed only when `APP_ENV` is local, dev or test.
- Impact: Anyone reaching a non-prod API can enqueue ping jobs and read job status.
- Proposed fix: Require auth (admin role) once spec 002 lands.
- Target: spec 002 (Auth).    Status: Open

### TD-0010 Worker log lines printed twice
- Type: code    Severity: low    Introduced: 2026-12-04, Foundation/arq-worker/005 (`backend/app/worker.py`)
- Description: arq CLI configures its own logging; our `configure_logging` in the startup hook adds a second handler.
- Impact: Duplicated, mixed-format worker logs.
- Proposed fix: Pass a log config to arq or make `configure_logging` replace handlers.
- Target: Foundation/instrumentation/011.    Status: Resolved (2026-12-05, Foundation/instrumentation/011: `configure_logging` clears arq handlers, keeps propagation; test_ac_fnd_14_configure_logging_single_json_handler)

### TD-0011 arq 0.25 uses deprecated redis `close()`
- Type: dependency    Severity: low    Introduced: 2026-12-04, Foundation/arq-worker/005 (`backend/pyproject.toml`)
- Description: `Worker.close()` calls redis `close()`, deprecated since redis-py 5.0.1; DeprecationWarning in tests.
- Impact: Breaks if redis-py removes `close()`.
- Proposed fix: Upgrade arq when a release uses `aclose()`; else pin redis below the removal version.
- Target: Foundation/verify-and-ci/010.    Status: Open

### TD-0012 Langfuse installs the global OpenTelemetry tracer provider
- Type: architecture    Severity: medium    Introduced: 2026-12-04, Foundation/langfuse-tracing/006 (`backend/app/core/tracing.py`)
- Description: With keys set, `Langfuse()` replaces the global OTel `TracerProvider` (verified: ProxyTracerProvider -> TracerProvider).
- Impact: Foundation/instrumentation/011 OTel setup may conflict or send app spans to Langfuse.
- Proposed fix: In 011 build one `TracerProvider` in core and pass it to Langfuse via `tracer_provider=`.
- Target: Foundation/instrumentation/011.    Status: Resolved (2026-12-05, Foundation/instrumentation/011: core/telemetry.py owns the provider, Langfuse gets `tracer_provider=`; test_ac_fnd_14_langfuse_reuses_core_provider)

### TD-0013 `/metrics` reachable by anyone who can reach the API
- Type: security    Severity: medium    Introduced: 2026-12-05, Foundation/instrumentation/011 (`backend/app/core/metrics.py`)
- Description: Per D-0029 `/metrics` has no auth; internal-only exposure is not yet enforced anywhere.
- Impact: Route names and traffic volumes visible if the API port is public.
- Proposed fix: Block `/metrics` at the reverse proxy / network policy in deployment configs.
- Target: deployment milestone (TBD).    Status: Open

### TD-0014 Floating base and service image tags
- Type: dependency    Severity: low    Introduced: 2026-12-05, Foundation/compose-stack/009 (`backend/Dockerfile`, `../RAG_FRONTEND/Dockerfile`, `docker-compose.yml`)
- Description: `python:3.12-slim`, `ghcr.io/astral-sh/uv:0.9`, `node:22-alpine`, `neo4j:5-community` are not pinned to a patch version or digest (Qdrant: TD-0008).
- Impact: Rebuilds can pick up changed images; non-reproducible builds.
- Proposed fix: Pin patch versions or digests; let a dependency bot bump them.
- Target: Foundation/verify-and-ci/010 or later.    Status: Open

### TD-0015 Langfuse shares the core Postgres database and role
- Type: security    Severity: low    Introduced: 2026-12-05, Foundation/compose-stack/009 (`docker-compose.yml`)
- Description: Profile `observability` puts Langfuse in schema `langfuse` of the `rag` database with the app's credentials; `langfuse-worker` has no healthcheck.
- Impact: Larger blast radius if Langfuse is compromised; worker failure not visible in `docker compose ps`.
- Proposed fix: Dedicated database and role via a Postgres init script; add a verified worker healthcheck.
- Target: before any shared/non-local deployment.    Status: Open

### TD-0016 Monitoring profile shortcuts
- Type: security    Severity: low    Introduced: 2026-12-05, Foundation/monitoring-profile/012 (`docker-compose.yml`, `monitoring/`)
- Description: Loki and OTel collector images have no shell, so no Docker healthcheck (health = Prometheus `up`); collector runs as root to read Docker log files and tails every `json-file` container on the host (non-app ones as service_name unknown); cAdvisor is privileged; no trace backend, spans go to the debug exporter; Grafana has no dashboards yet.
- Impact: `docker compose ps` cannot show Loki/collector health; other local projects' json-file logs may land in Loki; local-only privilege.
- Proposed fix: Healthcheck sidecar or collector `healthcheckv2`; filter by container label; dashboards as code; trace backend if needed (new ADR).
- Target: before any shared/non-local deployment.    Status: Open

### TD-0017 `make verify` needs network; CI not yet run on GitHub
- Type: test    Severity: low    Introduced: 2026-12-06, Foundation/verify-and-ci/010 (`Makefile`, `.github/workflows/verify.yml`)
- Description: pip-audit and npm audit query online advisory databases, so verify fails offline and a new upstream CVE can fail an unrelated change; neither workflow has run on GitHub yet (no push / no RAG_FRONTEND remote).
- Impact: Offline local verify impossible; CI config unproven.
- Proposed fix: Push and record the first green run in tasks.md evidence; document audit failure handling per spec 001 plan (accept via decisions.md).
- Target: first push of feat/foundation.    Status: Open

### TD-0018 DEFAULT_TENANT_ID override can diverge from the seeded tenant
- Type: design    Severity: low    Introduced: 2026-12-06, Auth/schema-migration/002 (`alembic/versions/0002_auth.py`, `core/config.py`)
- Description: Migration 0002 seeds a fixed tenant UUID (reproducible history); `DEFAULT_TENANT_ID` is still env-overridable, so an override points at a tenant that does not exist. A unit test pins the settings default to the migration constant.
- Impact: Admin seed / user creation would fail on FK with an overridden value.
- Proposed fix: Auth/admin-seed/004 checks the configured tenant exists at startup and fails fast; or drop the env override.
- Target: Auth/admin-seed/004.    Status: Resolved 2026-12-06, Auth/admin-seed/004: `seed_admin` raises `TenantMissingError` (test_ac_auth_02_missing_default_tenant_fails_fast).

### TD-0019 No rehash when Argon2 parameters change
- Type: design    Severity: low    Introduced: 2026-12-06, Auth/password-hashing/003 (`modules/auth/security.py`)
- Description: `verify_password` does not detect hashes made with older Argon2 cost parameters; pwdlib `verify_and_update` could rehash on login.
- Impact: Hashes stay at old cost until password change, if defaults are raised later.
- Proposed fix: Use `verify_and_update` in the login flow and persist the new hash.
- Target: Auth/login-tokens/005 or later.    Status: Open

### TD-0020 Login lockout side channels
- Type: security    Severity: low    Introduced: 2026-12-07, Auth/lockout/007 (`modules/auth/service.py`, `repository.py`)
- Description: Wrong password on a known email commits the counter (extra DB write vs unknown email), and the user row is locked `FOR UPDATE` during the Argon2 verify, so logins for one email run serially.
- Impact: Small timing signal for email existence; an attacker can slow one victim's logins.
- Proposed fix: Verify without the lock, then re-select `FOR UPDATE` only to update the counter; consider a no-op write on unknown email. Per-IP login rate limit (Auth/rate-limit/009) reduces both.
- Target: after Auth/rate-limit/009, re-assess.    Status: Open

### TD-0021 Wrong current password on /auth/password is not counted toward lockout
- Type: security    Severity: low    Introduced: 2026-12-07, Auth/user-management/008 (`modules/auth/service.py` change_password)
- Description: A holder of a stolen access token can guess the current password; failures do not increment `failed_logins`.
- Impact: Guessing limited only by the per-user rate limit (Auth/rate-limit/009) and the 15-minute access token lifetime.
- Proposed fix: Count failures in change_password toward FR-AUTH-12 lockout (needs owner confirmation: locks the account mid-session).
- Target: re-assess after Auth/rate-limit/009.    Status: Open

### TD-0022 Login per-IP limit uses the direct peer address
- Type: design    Severity: medium    Introduced: 2026-12-07, Auth/rate-limit/009 (`modules/auth/service.py` rate_limit_login)
- Description: The per-IP login limit keys on `request.client.host`. If logins go through the Next.js server or a reverse proxy, every user shares the proxy's IP and the 10/min limit becomes global. `X-Forwarded-For` is not trusted because no trusted-proxy list exists.
- Impact: Legitimate logins may be throttled together behind a proxy; per-IP protection only works for direct clients.
- Proposed fix: Settings for trusted proxy hops/CIDRs (e.g. uvicorn `--forwarded-allow-ips`), then key on the forwarded client IP. Decide with the frontend login milestone.
- Target: frontend login milestone (14).    Status: Open

### TD-0026 Chunked uploads are spooled fully before the size check
- Type: security    Severity: low    Introduced: 2026-12-07, Ingestion/upload-api/005 (`modules/ingestion/api.py` limit_request_size)
- Description: Requests with Content-Length above the cap get 413 before parsing; a chunked request without Content-Length is spooled to disk by Starlette and only then rejected by validation.
- Impact: An Admin (only role allowed) could fill API temp disk with one large chunked request.
- Proposed fix: Enforce a body byte limit at the reverse proxy (deployment milestone), or a streaming ASGI body-size middleware for /documents.
- Target: deployment / hardening milestone.    Status: Open

### TD-0027 Infected object may remain if its delete fails
- Type: security    Severity: medium    Introduced: 2026-12-07, Ingestion/malware-scan/006 (`modules/ingestion/scanners.py` scan_version)
- Description: The version is committed `rejected` and `malware_rejected` logged before the object delete; if MinIO fails then, the infected original stays stored (logged `malware_object_delete_failed`). Downloads of rejected versions still work if the object exists.
- Impact: Malware bytes kept in storage until cleaned up; an Admin could download them.
- Proposed fix: 008 sweep deletes objects of `rejected` versions; download refuses `rejected` versions.
- Target: Ingestion/pipeline-job/008.    Status: In progress 2026-12-07: 008 sweep deletes originals of versions rejected in the last 24 h (exists check first). Still open: a delete failing for > 24 h leaves the object, and download does not refuse `rejected` versions.


### TD-0028 Docling conversions serialized per worker process
- Type: performance    Severity: low    Introduced: 2026-12-07, Ingestion/parsing/007 (`parsing.py` `_convert_lock`)
- Description: Docling does not document `DocumentConverter.convert` as safe for concurrent calls, so one lock serializes parses in a process.
- Impact: Several ingest jobs in one worker parse one after another; throughput limited to one document per worker process.
- Proposed fix: Confirm Docling thread safety, or set Arq `max_jobs` for parse work / add worker processes within the memory cap.
- Update 2026-12-08: Presidio redaction is serialized the same way (`PresidioRedactor._run_lock`), and the worker runs one job at a time (`max_jobs=1`, D-0055), so ingestion throughput is one document per worker; scale by adding worker replicas.
- Target: Ingestion/pipeline-job/008 or later.    Status: Open

### TD-0039 Chunking module predates the module design rules
- Type: architecture    Severity: medium    Introduced: 2026-12-10, architecture review (D-0070)
- Description: chunking has its own `RetryLater`/backoff/Arq wrappers (MD-7); index lifecycle written from five indexer helpers and `reindex`, `CLEANUP_PENDING` marker in `error` (MD-10); notifier built three ways in main, worker and routes (MD-5); sweep re-lists every ready version per run, no batch cap (MD-8); `IngestionReader` built per request and read in three transactions per run.
- Impact: lifecycle and wiring bugs have no locality; sweep cost grows with the corpus.
- Proposed fix: after spec 004 is committed: adopt `core.jobs`; index-state lifecycle module with a `cleanup_pending` column (additive migration, backfill); one notifier factory; capped sweep plan; reader built once with a consistent snapshot.
- Target: right after Chunking/008.    Status: Open

### TD-0040 Ingestion and auth wiring gaps against the module design rules
- Type: architecture    Severity: low    Introduced: 2026-12-10, architecture review (D-0070)
- Description: ingestion routes (`getattr`) and `jobs._deps` (`ctx.get`) fall back to `NULL_NOTIFIER` in production (MD-5); `ingestion/notify.py` is a shallow file plus six re-export blocks in `service.py` (MD-2); Drive jobs use `repo=None` test hooks (MD-9); worker `ctx` string keys, chunking depends on ingestion startup creating `db_engine` (MD-5); `auth.service.get_settings` used by ingestion though unrelated to auth, `get_repo`/`get_rate_limiter` exported (MD-1); ingestion tests import `auth.models`/`auth.security` (MD-6).
- Impact: wiring mistakes disable indexing silently until a sweep; cross-module coupling in tests.
- Proposed fix: with TD-0039 (same files hold uncommitted Chunking/007 work): move `get_settings` to `core`, fold notify into service, fail-fast wiring, worker-owned engine, auth test helper, Drive jobs as logic + wrapper.
- Target: with TD-0039.    Status: Open

### TD-0041 Qwen3 query embedding without the query instruction
- Type: quality    Severity: low    Introduced: 2026-12-12, Retrieval/core-ai/001
- Description: `embed_query` embeds the raw query, like a document. Qwen3-Embedding is trained to take queries with an instruction prefix (`Instruct: <task>\nQuery: <q>`), documents without; skipping it can cost some retrieval quality (model card, not measured here).
- Impact: possibly lower dense recall with `EMBED_PROVIDER=local`; no effect with `openai`.
- Proposed fix: provider-specific query prefix in `app/core/ai/embedding.py`, measured against the golden set in the evaluation milestone.
- Target: evaluation milestone.    Status: Open

### TD-0042 Retrieval search p95 above the 1 s target with Cohere
- Type: performance    Severity: medium    Introduced: 2026-12-12, Retrieval/telemetry/006 (AC-RET-09)
- Description: 50 local searches with a Cohere trial key: p95 1090 ms with the 0.6 s rerank timeout (D-0084), 12/50 reranks timed out (degraded). Cohere averages ~600-740 ms per call from here; query embedding on Ollama ~200 ms.
- Impact: NFR-RET-01 not met; timed-out searches lose reranking quality.
- Proposed fix: re-measure with a production Cohere key; options: local cross-encoder adapter (ADR if default), embedding the query once per conversation turn, smaller candidate count.
- Target: before Agent L1 (roadmap step 6) latency budget is set.    Status: Open

### TD-0043 Picture description is slow per picture on the local vision model
- Type: performance    Severity: medium    Introduced: 2026-12-12, Figures/pipeline-and-check/003 (spec 006)
- Description: Qwen2.5-VL 7B on native Ollama took ~69 s for one diagram (first call, includes model load). With `VISION_MAX_PICTURES=30` a picture-heavy document could hold the single worker job (max_jobs=1, D-0053) for tens of minutes; `VISION_TIMEOUT_S=120` caps each call.
- Impact: ingestion latency for documents with many pictures; other uploads queue behind.
- Proposed fix: measure warm per-picture time; options: qwen2.5vl:3b, lower cap, describe in a separate job after `ready` (needs re-index of the version), keep the model loaded (`keep_alive`).
- Target: before Phase 1 load testing.    Status: Open

### TD-0044 Layout heuristics that the Bikes field guide still defeats
- Type: quality    Severity: low    Introduced: 2026-12-13, Figures/layout-structure/006 (spec 006)
- Description: (0) A heading right before a chart is still made its caption (FR-FIG-09), e.g. "Longer and more raked means steadier" on page 6, so that chart sits in the previous section. The page-6 flow strip (dark band of text boxes, not a picture) is read in two halves across the page columns. (1) Docling merged page 2's subtitle "One machine, five systems: ..." into a page-1 table-of-contents text item, so it is indexed on the wrong page; the same happened to page 8's pull quote ("The right bike is ..."), glued to a page-7 chart subtitle. (2) Grid cells Docling labels `caption` ("Double cradle", "Twin-spar / perimeter" on page 4) stay text, so those frame types do not get their own heading. (3) Grid detection can still misfire on two-column layouts with short (<= 40-word) bodies whose headings align. (4) Small rotated labels on charts (rake angle) are misread by qwen2.5vl:7b.
- Impact: some sections mis-scoped or mislabelled in retrieval; chart values may be wrong.
- Proposed fix: (1) split text items across page boundaries using cell provenance; (2) treat short `caption` items sharing a heading row as grid headings; (3) require 3+ cells or matching widths; (4) higher image scale for charts and pass the PDF text-layer labels inside the picture to the prompt.
- Target: next ingestion quality pass.    Status: Open

### TD-0045 Agent latency changes have no spec and the spec 009 HLD receipts are stale
- Type: process    Severity: low    Introduced: 2026-12-16, D-0109 (owner instruction, no spec)
- Description: The merged classify+rewrite call and the fast control model were built from the [spec 011 HLD](specs/011-agent-latency/hld.md) only; spec 011 has no spec.md, plan.md or tasks.md, so they have no FR/AC IDs or trace evidence. The spec 009 `hld.html` was redrawn for spec 011, but its `hld.*.json` receipts still describe the 009 version (new receipts are under `.archify/architecture-agent-latency-20261216-120000/review-1/`). The frontend flow graph (RAG_FRONTEND spec 008) may still expect a `rewriting` SSE step, which is no longer sent.
- Impact: traceability gap; the Admin flow view may show an empty rewrite stage.
- Proposed fix: write spec 011 retro (FR/AC for the merged call and fast model), refresh the 009 receipts, check the frontend step list.
- Target: next agent spec.    Status: Open
