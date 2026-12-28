# Spec: Tables, SQL retrieval and parent-child chunks

Feature code: TSQ
Status: Approved
Approved by: sagar rana (delegated, D-0170)      Approved on: 2026-12-24
Related ADRs: [ADR-0010](../../../docs/adr/0010-structured-table-queries.md), ADR-0001, ADR-0009 · HLD: [hld.md](hld.md) · Decisions: D-0169, D-0170

## Objective
Give correct answers to questions that need counting, adding, ranking or filtering over a table, and give the LLM enough surrounding text for the passages it finds.

## Problem
- Tables exist only as text chunks. A sum over 30 rows depends on which chunks were found and on the LLM's arithmetic.
- An XLSX formula cell with no saved value (files written by tools) is empty after parsing, so totals disappear.
- A 512-token chunk is a compromise: too large to match precisely, too small to hold a whole rule.

## Scope
- Store tables from every format as typed rows; keep them in step with versions, deletions and re-tags.
- A table question route in the agent, with validated queries.
- Fill simple XLSX formulas that have no saved value.
- Parent-child chunks for text and tables (table-aware children repeat the header).

## Non-scope
- Joins between tables, LLM-written SQL, writes, external databases (Phase 4).
- Vector search over the table catalogue.
- Any screen; the frontend ignores unknown steps (its BR-WEBORCH-02).

## Functional requirements
- FR-TSQ-01: When a version becomes active, a job stores its queryable tables. A new version replaces the old one's tables in one transaction; deleting the document removes them. A sweep repairs missed events.
- FR-TSQ-02: A table is queryable when it has at least 2 columns, 2 data rows and a header row with a unique name for every column. Leading title rows are skipped and kept as caption. A first row that holds a value of the column's own type (a number over numbers, a date over dates; a year over amounts is allowed) is data, so the table has no header. Other tables stay chunk-only.
- FR-TSQ-03: Each table keeps its caption (title rows, a one-cell title table just above it, or a short lead-in text), section path and page, so units such as "INR crore" stay with the data.
- FR-TSQ-04: A column is `number` or `date` only when every non-empty cell parses as one; otherwise `text`. Currency signs, thousands separators and `%` are accepted. `-`, `NA`, `N/A` and `nil` count as empty. A column that mixes `%` cells with plain numbers is `text`, and so is one with decimal commas (`99,95`). Excel's accounting format (`$ (10.00)`, `$ -` for zero) is a number. Percent and currency cells carry the precision the sheet displays.
- FR-TSQ-05: Rows whose first filled text cell (numbers and empty marks are passed over) is `Total`, `Subtotal`, `Grand total`, `Sum`, `Carried forward` or `Brought forward`, also bold or with a unit in brackets, are marked and left out of queries. So are a named total (`Total West`, `West total`, `West | Total`) when every number in it is the sum of the same two or more rows above or below, or of the group it names (short numbers alone are no proof), and rows that are a label only: one text over the whole width, or only the first cell filled (in a two-column table only a note). A named total whose numbers do not add up makes the table chunk-only, because it could be a record (`Total loss`) or a total; one without a number stays a record (D-0184).
- FR-TSQ-06: Consecutive tables of one section with the same header (a table cut by a page break) are stored as one, also when the second part has no header and starts with a data row. A table that follows directly with the same number of columns starts another table only when it has a title of its own over its whole width (not the title above again), or repeats the names above its number and date columns; words over numbers alone can be a header or a row such as `Agra | Pending`. The same holds after an empty or one-cell table, after a table that could not be read, and for a part of another width, unless that part has no number or date below a table that has them. In every other unclear case (also when a row does not fit) neither is stored: a total over a part would be wrong. A table with a title row of its own is a separate table. Text found on three or more pages (logo, page header or footer) between two parts on consecutive pages is passed over. When other text, a repeated heading or another table stands between the parts, neither is stored if the later rows could belong to the earlier table: they are data without a header, or the same header on the next page without a lead-in of its own (ending in `:` or starting with `Table`, `Annex`, `Schedule` or `Exhibit`). A title or heading seen on an earlier page, also with "continued", "cont'd" or a page number, is not its own. The same holds when the page break cuts a row or adds a column to the header (D-0184).
- FR-TSQ-07: An XLSX formula cell with no saved value is computed at parse when it is `SUM`, `AVERAGE`, `MIN`, `MAX` or `COUNT` over one range of its own sheet. Other formulas stay empty, and so does one whose range holds an error, a value that is not known, a date or duration (except for `COUNT`), or more than 100,000 cells.
- FR-TSQ-08: The classify call also returns `needs_table`. When set, the agent asks the table source before retrieval; retrieval still runs.
- FR-TSQ-09: Candidate tables are ranked by full-text match of the question over title, caption, section, column names and cell values, inside the caller's scope, at most `TABLE_CANDIDATES`.
- FR-TSQ-10: The LLM returns a typed plan: table, columns, filters, group by, aggregates, order, limit. It never returns SQL. Code checks every table, column, operator and value type, then builds bound-parameter SQL (ADR-0010).
- FR-TSQ-11: A plan that fails the check is sent back once with the reason. The check also fails when the question names a known value of a column (such as `South`) and the plan neither filters nor groups on that column. A second failure, or a plan choosing no table, gives no table evidence.
- FR-TSQ-12: The evidence states the caption, the filters and calculation used, how many rows matched, and the result rows (at most `TABLE_MAX_ROWS`, saying when more exist).
- FR-TSQ-13: With `CHUNK_PARENT_CHILD_ENABLED`, each chunk (the parent) is split into children of `CHUNK_CHILD_TOKENS`. Children are embedded with the parent's context and searched; table children repeat the header.
- FR-TSQ-14: Retrieval keeps the best-ranked child per parent and returns the parent's text. Points without a parent behave as before.
- FR-TSQ-15: Changing the setting marks documents outdated and the sweep re-indexes them.

## Non-functional requirements
- NFR-TSQ-01: Each query runs in a read-only transaction with a `TABLE_QUERY_TIMEOUT_MS` statement timeout.
- NFR-TSQ-02: Logs and metrics carry ids, counts and outcome names, never questions, cell values or plans. Langfuse carries content only with the content flag.
- NFR-TSQ-03: Turns without `needs_table` make no extra LLM call.
- NFR-TSQ-04: `tables` is reached only through `service` and `schemas` (C-ARCH-1).

## Business rules
- BR-TSQ-01: A caller gets data only from tables of documents in their scope (department and classification). The document is checked again with ingestion just before the result is returned; a moved, deleted or superseded document gives nothing.
- BR-TSQ-02: Table text is taken from the PII-redacted parsed output, never the original file.
- BR-TSQ-03: Any failure in the table route is recorded in `degraded` as `table` and the turn continues with chunk retrieval.
- BR-TSQ-04: Table evidence is cited like any passage: document, section, page.

## User scenarios
Given the loan portfolio register, When a Loans & Credit user asks "What is the total home loan exposure in the West region?", Then the answer is the exact sum over the West rows and cites the register.
Given a user without access to Loans & Credit, When they ask the same, Then no figure from the register appears.

## Edge cases
- Filter value in a different case or with spaces: matched ignoring case and outer spaces.
- No row matches: the evidence says 0 rows matched; a sum is reported as "no data", not 0.
- Column named twice, header missing: chunk-only.
- Table larger than `TABLE_MAX_STORED_ROWS`: not queryable, logged with counts; a partly stored table would give wrong totals.
- Aggregating a text column: rejected, except `count`.

## Error handling
Database, LLM or timeout failure: BR-TSQ-03. Index job failure: retried with backoff, then `failed` with a safe message; older tables stay until replaced.

## Security and permissions
Scope comes from the server (`TurnInput.scope`). No new HTTP route. All values are bound parameters; column references are our own keys (`c0`, `c1`), never text from the document or LLM.

## Acceptance criteria
- AC-TSQ-01: Uploading the register stores 3 tables with the right column types, caption and row counts; a new version replaces them; deletion removes them.
- AC-TSQ-02: A formula total with no saved value is stored as its computed number.
- AC-TSQ-03: A sum with a filter returns the exact figure computed independently from the file; total rows are not counted twice.
- AC-TSQ-04: Plans with an unknown column, wrong operator, or SQL text in a value never change what is read; the last returns no row or a rejection.
- AC-TSQ-05: Another tenant, another department, and a classification above the caller's get no candidates and no result, including after a re-tag that has not been processed yet.
- AC-TSQ-06: A flagged turn puts the table evidence first and cites it; an unflagged turn makes no table call; a failing table source still answers from chunks with `degraded: ["table"]`.
- AC-TSQ-07: With parent-child on, children fit `CHUNK_CHILD_TOKENS`, one hit per parent is returned, and its text is the parent's. With it off, chunks are the same as before.
- AC-TSQ-08: A write or a slow statement inside the query transaction is refused by Postgres.
- AC-TSQ-09: Live with the local model: at least 8 of 10 register questions give the correct figure.
- AC-TSQ-10: Parent-child on and off are compared on the golden retrieval questions and the default follows the result.

## Dependencies
Specs 003, 004, 005, 008, 009, 013. No new package: `openpyxl` is already installed by Docling.

## Open questions
None.
