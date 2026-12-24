# ADR-0010: Typed query plans for table questions

- ID: ADR-0010
- Status: Accepted
- Date: 2026-12-24
- Accepted by / on: sagar rana (delegated, D-0170) / 2026-12-24
- Related specs: [018 Tables + SQL](../../.project/specs/018-tables-sql/spec.md)
- Supersedes / Superseded by: -

## Context
The router needs SQL retrieval (D-0016). The default model is a local 7B, questions come from untrusted users, and table content comes from uploaded files.

## Problem
Turn a question into a database query without giving the model, the user or a document control over the SQL.

## Decision
- Rows of every queryable table live in one generic table, cells as JSONB keyed by our own column keys (`c0`, `c1`).
- The LLM fills a typed plan (table, columns, filters, group by, aggregates, order, limit). Code checks it against the stored column list and builds the statement with bound parameters.
- The statement runs in a read-only transaction with a statement timeout and a row limit, always filtered to one table id already checked against the caller's scope.

## Alternatives considered
- LLM-written SQL with a parser and a read-only role: more flexible (joins), but a new dependency, a larger attack surface, and more errors from a 7B model.
- Fixed templates only: safest, but too few questions fit.
- One physical table per upload: DDL from file content, and hard to scope and remove.

## Consequences
- No joins, nested queries or calculations between columns; adding one means extending the plan type.
- Casting JSONB per row is slower than typed columns; row counts are capped.
