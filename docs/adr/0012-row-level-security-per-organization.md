# ADR-0012: Postgres row-level security per organization

- ID: ADR-0012
- Status: Proposed
- Date: 2026-12-29
- Accepted by / on: -
- Related specs: [022 Organizations](../../.project/specs/022-organizations/spec.md)
- Supersedes / Superseded by: settles the Postgres part of the isolation question in D-0032; leaves [ADR-0009](0009-collection-per-department.md) unchanged

## Context
Many organizations will share one database (D-0198). Today isolation rests on a `tenant_id` filter in every query. The app and the migrations connect as the same Postgres superuser, which no row-level policy can restrict.

## Problem
One forgotten filter must not show an organization's data to another. Some work (sign-in, sign-up, sweeps) starts before the organization is known.

## Decision
- Three database roles. The **owner** runs migrations and backups. **`rag_app`** serves requests and jobs. **`rag_system`** does the few things that cross organizations. Neither of the last two is a superuser, owns tables or has `BYPASSRLS`.
- Every table with organization data has `tenant_id`, row-level security enabled, and one policy for `rag_app`: `tenant_id` equals the transaction setting `app.tenant_id`, for reading and writing. When the setting is missing, nothing matches. The `tenants` table compares its own `id`.
- A session is opened for one named organization. The setting is local to the transaction and is set again at the start of every transaction, so pooled connections never carry it over and a commit in the middle of a request does not lose it.
- `rag_system` has grants and policies only for the tables and columns its tasks need: accounts, organizations, tokens, invites, and the ids, times, status fields, storage keys and score values that sweeps and platform metrics read. It cannot read document text, chunks, message text or table rows. Sweeps find work with it and process each item in a `rag_app` session.
- The existing `tenant_id` filters stay. Row-level security is the second barrier.
- A test reads the Postgres catalog and fails when a table has neither a policy nor an entry in a short list of exceptions.

## Alternatives considered
- Application filters only: one mistake leaks data. Rejected.
- A schema or database per organization: stronger, but migrations, pools and backups multiply with each sign-up. Rejected.
- A context variable instead of a named organization: less code to change, but a session opened in the wrong place would silently use the wrong organization. Rejected.

## Consequences
- Every place that opens a session must name its organization; the change touches the API and all worker jobs.
- A missed place gives empty results, not an error. Tests must run as `rag_app`.
- Three database passwords instead of one. The roles are not part of a database dump, so a restore must create them first.
- Qdrant, Neo4j, Redis and file storage are not covered; they keep their own tenant keys and get their own two-organization tests.
