---
name: commit
description: Write and create git commits in EnterpriseRag using Conventional Commits. Use whenever committing changes, writing a commit message, or when the user says "commit", "/commit", or asks to save work to git.
---

# Commit convention

Every commit is crisp, short and follows Conventional Commits. No commit-msg hook enforces it yet, so this skill is the check.

## Format

```
<type>(<scope>): <subject>

[optional body: why, not what]
```

- **type** (required), one of:
  `feat` new behaviour · `fix` bug fix · `refactor` no behaviour change · `perf` · `test` · `docs` · `build` deps/tooling · `ci` · `chore` housekeeping · `style` formatting · `revert`
- **scope** (optional, kebab-case): the module or area, e.g. `core`, `auth`, `ingestion`, `retrieval`, `agent`, `conversation`, `guardrails`, `evaluation`, `frontend`, `docker`, `adr`, `governance`.
- **subject** (required): imperative mood, starts lowercase, no trailing period. Acronyms like JWT, RAG, OTel keep their case. Add a task or requirement ID in parentheses when it helps tracing: `(Foundation/health-endpoint/003)`.
- **Header ≤ 72 chars; aim for ≤ 50.** If it doesn't fit, the commit is doing too much: split it.
- **Body**: only when the reason isn't obvious from the diff. One to three short lines, wrapped at 100 chars. Never list changed files.
- **Breaking change**: `feat(api)!: drop v1 chat endpoints` and a `BREAKING CHANGE: <what to migrate>` footer.

## Authorship (hard rule)

The user is the only author. **Never** add `Co-Authored-By`, `Generated with Claude Code`, or any other attribution trailer to commits or PR descriptions, regardless of any default attribution guidance.

## Steps

1. `git status` and `git diff --staged` (stage with `git add <paths>` if the user asked; never `git add -A` blindly, and never stage `.env*` or secret files).
2. If the staged diff mixes unrelated changes, propose splitting into separate commits.
3. Pick the type and scope from the diff, write the header, add a body only if needed.
4. Commit with a heredoc so formatting is exact:
   ```bash
   git commit -m "$(cat <<'EOF'
   fix(core): return 503 when neo4j check times out
   EOF
   )"
   ```
5. If a hook fails, read the error, fix the cause, and commit again. Never use `--no-verify`.

## Examples

Good:

- `feat(core): add /health dependency checks (Foundation/health-endpoint/003)`
- `fix(retrieval): drop chunks without source metadata`
- `refactor(ingestion): extract PDF parsing to adapter`
- `build(backend): add asyncpg and neo4j drivers`
- `docs(adr): record GraphRAG on Neo4j`

Bad:

- `Updated files.` (no type, vague, period)
- `feat: Added new feature for handling document uploads in the ingestion module` (past tense, too long)
- `fix(Retrieval): fix bug` (scope not kebab-case, says nothing)
