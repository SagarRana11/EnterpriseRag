# Workflow: Change management

Covers changes to requirements, business rules, architecture, API contracts, DB schemas, dependencies, and refactoring. Approval boundaries: [constitution](../constitution.md#approval-boundaries).

1. [ ] Identify affected spec IDs, ADRs, modules, tests, contracts.
2. [ ] Assess backward compatibility and data migration impact.
3. [ ] Write proposal: spec amendment (new IDs, never rewrite meaning of old ones), new ADR (Proposed), or both.
4. [ ] Get owner approval where required; log in [decisions](../decisions.md).
5. [ ] Implement and verify via gates G1–G5.
6. [ ] Update affected docs. Supersede Accepted ADRs with a new ADR and link both ways; never edit them in substance. Changed decisions get a new `decisions.md` entry naming the one it supersedes (C-AI-7).

Trivial changes (typos, small fixes, patch bumps): no spec; steps 5–6 only.
