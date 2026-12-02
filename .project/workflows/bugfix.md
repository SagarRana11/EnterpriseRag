# Workflow: Bug fix

Rules: [constitution](../constitution.md).

1. [ ] Reproduce with a failing test (reference AC ID if the bug violates one).
2. [ ] Fix with minimum change (G2).
3. [ ] `make verify` exits 0 (G3).
4. [ ] If not fully fixed or debt remains, record in `known-issues.md` (create if absent).
5. [ ] Update `progress.md` (G5).
