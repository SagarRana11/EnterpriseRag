---
name: code-comments
description: Comment convention for EnterpriseRag (Python backend, Next.js frontend) — comments are crisp, explain business or security rules only, and name the rule's source. Use whenever writing, editing or reviewing comments or docstrings in this repo, and whenever writing new code (to decide whether a comment is needed at all).
---

# Comment convention

**Default: no comment.** Names, types and tests say what the code does. A comment earns its place
only by explaining a **business or security rule** a reader could not get from the code.

## Write a comment when

- The code implements a product rule: who may see documents, what a response may cite,
  retention, ingestion limits, retrieval or grounding behaviour.
- The code enforces a security rule (auth, role checks, guardrails, no data leakage) that would
  look like an arbitrary restriction without it.
- A value is an agreed constant (a size limit, a timeout, a retention period).

Every such comment names its source, so it can be traced and kept in sync:

- `FR-XXX-NN` / `AC-XXX-NN` for requirements in `.project/specs/`
- `D-NNNN` for owner decisions in `.project/decisions.md`
- `C-XXX-N` for constitution rules in `.project/constitution.md`
- `ADR NNNN` for decisions recorded in `docs/adr/`

## Don't write a comment when

- It restates the code: `# increment retries`, `# loop over chunks`, `"""Get the document."""`
- It explains _how_ a library or language feature works. Technical reasoning belongs in an ADR
  or `.project/LEARNINGS.md`; if code must not be "simplified" back into a bug, leave a pointer
  and nothing else: `# L-0003`, `# ADR 0002`
- It narrates history: "added", "fixed", "changed from", "new", "previously", task IDs without
  a reason, author names, dates.
- It is a TODO without a tracked item. Use `# TODO(TD-NNNN): <what>` with an entry in
  `.project/TECHNICAL_DEBT.md`, or a task ID.
- It is commented-out code. Delete it; git keeps it.

## Style

- **One line.** Two at most. If it needs a paragraph, the rule belongs in a spec, decision or
  ADR, and the comment points there.
- Say _why_, in plain words, present tense. Start with the rule, not with "This function...".
- Docstring on a public function or class only when it states a contract callers must know (a
  guarantee, a precondition, an invariant). Not for parameters the type hints already show.
  No module docstrings that only repeat the file name.
- No secrets, real names, personal data or document content in comments, even as examples.
- Lint and type suppressions always carry a reason:
  `# noqa: S106  # test-only value`, `# type: ignore[call-arg]  # L-0003`.
  Frontend: `// eslint-disable-next-line <rule> -- <why>`.

## Examples

Good:

```python
# Only Admin may view source documents (C-SEC-3, D-0003).
if user.role is not Role.ADMIN:
    raise PermissionDenied

# /health exposes only ok/down, never errors or versions (spec 001 Security).
return HealthResponse(status=status, dependencies=deps)

# Uploads above 50 MB are rejected (D-0016).
MAX_UPLOAD_BYTES = 50 * 1024 * 1024

# L-0002
model_config = SettingsConfigDict(extra="ignore")
```

Bad:

```python
# Check if the user is admin            → restates the code
if user.role is Role.ADMIN: ...

# Fixed bug where jobs ran twice        → history; belongs in the commit message
# asyncpg wants postgresql:// not postgresql+asyncpg://  → library mechanics; LEARNINGS or ADR
def load(doc_id: str) -> Document:
    """Load a document.

    Args:
        doc_id: the document id          → says nothing the signature doesn't
    """
# old = legacy_chunk(text)              → dead code
```

## When reviewing

For each comment ask: does it state a business or security rule, with its source? If not,
delete it, move the reasoning to a spec, decision, ADR or learning and leave a pointer, or
reword it.
