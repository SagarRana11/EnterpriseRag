# ADR-0013: Privacy module, review gate and approved values

- ID: ADR-0013
- Status: Accepted
- Date: 2026-12-29
- Accepted by / on: sagar rana, 2026-12-29 (D-0219)
- Related specs: [023 PII policies and review](../../.project/specs/023-pii-policies/spec.md)
- Supersedes / Superseded by: -

## Context
Personal data is masked by one fixed rule set inside the ingestion pipeline, and masked again before every cloud provider and in every answer. The owner wants policies on three levels, approval before indexing, and values a policy keeps to be usable in answers (D-0217).

## Problem
Where do policies and reviews live, how does a person's approval fit into an automatic pipeline, and how do later steps know that a value was approved?

## Decision
- A new module `privacy` owns policies, context labels, reviews and their audit log. It meets ingestion through two ports: ingestion opens a review, privacy releases or rejects a version.
- Finding personal data (core/guardrails) is separate from deciding what to do with it (privacy).
- The only way into the index is the release of an approved revision. A re-evaluated document becomes a new version, so indexers need no change and approved versions are never overwritten.
- A value counts as approved for one question when it stands in a retrieved passage from a reviewed version. No list of approved values is stored.
- Approved values are sent to configured cloud providers. All other personal data leaves only as temporary identifiers.
- Original files and review copies are encrypted by the application.

## Alternatives considered
- Everything inside ingestion: no new module, but it is already the largest and policies change for other reasons. Rejected.
- A stored list of approved values: exact, but a second copy of personal data to protect and keep current. Rejected.
- Approved values as identifiers for cloud providers, recommended by the agent: nothing personal would leave the platform. The owner chose to send them.
- Encryption by the object store: less code, but it needs a key service in MinIO, and anyone with bucket access could still read files. Rejected.

## Consequences
- With a cloud provider configured, approved personal data leaves the platform. The policy editor warns about it.
- Indexing waits for people. Documents nobody reviews are never searchable.
- Search, chat, evaluation and graph extraction need to know which passages come from reviewed versions.
- An encryption key has to be managed and backed up apart from the data.
