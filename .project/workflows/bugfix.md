# Workflow: Bug fix

Rules: [constitution](../constitution.md).

1. [ ] Reproduce with a failing test (reference AC ID if the bug violates one).
2. [ ] Fix with minimum change (G2).
3. [ ] `make verify` exits 0 (G3).
4. [ ] Remaining defect → `known-issues.md` (create if absent); remaining debt → `TECHNICAL_DEBT.md`; lesson → `LEARNINGS.md`.
5. [ ] Update `progress.md` (G5).
