# HLD: Tables + SQL and parent-child chunks (018), GraphRAG (019)

One design for roadmap steps 12 and 13, two specs: [018 Tables + SQL](spec.md) and [019 GraphRAG](../019-graphrag/spec.md). Diagram: [hld.html](hld.html). Decisions: D-0169, D-0170. ADRs: [0010](../../../docs/adr/0010-structured-table-queries.md), [0011](../../../docs/adr/0011-graph-per-department-extraction.md).

## Concept
Chunk search answers "what does the text say". It fails on two kinds of question:
- **Calculation over a table** ("total home loan exposure in the West region"): the LLM sees some rows and does the sums itself. Fix: keep each table's rows in Postgres and let the database filter, group and add.
- **Links across documents** ("what is affected if the credit policy changes"): similar text is not the same as connected text. Fix: keep entities and relations in Neo4j and follow the links.

Chunk search always still runs. A table answer or a graph answer is **extra evidence** put in front of the passages, with a normal citation. If the table or graph part fails, the turn is answered from chunks as today.

Parent-child chunks are the third part: search small chunks, give the LLM the larger block they came from.

## Architecture
- **New module `tables`** (owns `data_tables`, `data_table_rows`, `table_index_state`): reads parsed output through `ingestion.service.IngestionReader`, stores typed rows, answers questions through `TableQueryService.answer`.
- **New module `graphrag`** (owns the Neo4j data and `graph_departments`, `graph_extracts`, `graph_index_state`): reads chunks through `chunking.service`, extracts with an LLM, answers through `GraphQueryService.answer`.
- **`agent`** defines one port, `EvidenceSource` (question + scope in, `Hit`s out); both services implement it. The classify call gains two flags, `needs_table` and `needs_graph`. A new node `lookup` runs the flagged sources in parallel before retrieval.
- **`chunking`** gains child chunks (`parent_index`, `parent_text` in the payload), off or on by setting. **`retrieval`** keeps the best child of each parent and returns the parent's text.
- **`ingestion`** fills XLSX formula cells that have no saved value.
- **Composition roots** (`main.py`, `worker.py`) fan index events out to chunking, tables and graph (MD-5). No module imports another's internals (C-ARCH-1).

## Data flow
1. Version becomes active → events to chunking (`index_document`) and tables (`index_tables`). When chunks are indexed → `index_graph`, which leaves LLM work to `graph_backfill`.
2. `index_tables`: parsed table elements → header, caption, column types, total rows → Postgres, replacing the older version.
3. `graph_backfill` (only for departments switched on): chunks in batches → LLM → results cached in Postgres → written to Neo4j once per department.
4. Question → classify → `lookup`:
   - table: rank tables the caller can see → LLM fills a typed query plan → our code checks it and builds SQL → read-only transaction → result as evidence.
   - graph: find entities named in the question → follow up to 2 links with fixed Cypher → relations and their passages as evidence.
5. Before evidence is returned, each document is checked again with ingestion: still live, same version, still inside the caller's scope.
6. Retrieval → answer, as in specs 008 and 009.

## Key decisions
| Decision | Rejected alternative |
|---|---|
| LLM fills a typed query plan, code builds SQL (ADR-0010) | LLM writes SQL: larger attack surface, new parser dependency, weak on a 7B model |
| All sheets, plus document tables that pass a quality check | XLSX/CSV only (misses policy tables); every table (wrong headers give wrong numbers) |
| One generic rows table with JSONB cells | A physical table per upload: DDL at runtime, hard to scope and clean up |
| Graph copied per department, never linked across (ADR-0011) | Shared entities: a name could reveal another department's content |
| Graph switched on per department, own job, batches of chunks | Always on: too slow on local Ollama; inside index job: delays search |
| Relations also found without an LLM, from document codes such as `LC-POL-001` | LLM only: misses plain cross-references |
| Two specs, shipped in order | One spec: too large to review |

## Risks
- A 7B model can fill a wrong plan. The evidence states the exact filter and calculation used, so the answer can be checked; a rejected plan gets one repair try.
- Graph extraction quality and time on local Ollama: measured in 019 task 006.
- Parent-child changes retrieval quality: default chosen by measurement in 018 task 002.
