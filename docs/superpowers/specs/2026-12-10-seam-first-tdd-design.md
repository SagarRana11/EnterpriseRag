# Seam-first TDD: testing strategy change (draft)

Status: Approved and applied (D-0071, 2026-12-10). `testcontainers` and pruning list still need separate approval.

## Why

The backend has 1.25 lines of test per line of app code (8.6k test vs 6.9k app; 425 test
functions in 60 files). The reference project msh-careflow-backend has 0.64. Causes found:

- C-TST-1 asks for tests per AC ID, so tests grow with the spec, not with risk.
- Internal collaborators are faked (`ingestion_fakes.py`, `chunking_fakes.py`: 771 lines; 117
  mock/patch uses), so the same flow is tested twice: once against fakes (unit), once live
  (`*_live.py`).
- Contract tests are required at every boundary, including internal module interfaces.
- No rule limits where a test may be written, so services, APIs, hooks and repositories each get
  their own tests of the same behaviour.

Goal: keep test-first development, write fewer tests that each protect more, and cut test upkeep
during refactors.

## The strategy

1. **Seams agreed before tests.** For each task the Planner lists `Seams:` in `tasks.md`: the
   public interfaces the task is tested at, each with one line on what a test there catches and
   what it misses. The owner confirms them when approving the plan. A test outside a listed seam
   needs a reason in the task.
   Default seams: a module's `service` interface, its HTTP routes, its port adapters, pure
   functions with real logic.
2. **Red → green in vertical slices.** One test at a seam, the least code that passes, repeat.
   No writing all tests first. Refactoring happens in the Evaluator/review stage.
3. **Three test levels, chosen by the code:**

   | Code | Test | Runs in |
   |---|---|---|
   | Pure logic (chunker, sparse encoder, state rules, validators) | Unit, table-driven with `pytest.mark.parametrize` | `make verify` |
   | Module behaviour (service, routes, repository) | At the service or HTTP seam against real Postgres/Qdrant/Redis | `make verify-integration` |
   | External ports (OpenAI embeddings, Google Drive, ClamAV, LLM) | One contract suite per port, run against the fake and the real adapter | fake in `make verify`, real in `make verify-integration` |

4. **Mock only at system boundaries:** external APIs, time, randomness. Never fake our own
   modules, repositories or services. The fake of a port must pass that port's contract suite.
5. **Check through the interface.** Assert on what the seam returns or exposes (e.g. read back via
   the service), not by querying tables or asserting call counts on internal collaborators.
6. **Fixed case checklist per behaviour**, instead of one test per AC: happy path, permission
   denied, tenant isolation, failure. Skip a case that cannot apply.
7. **Traceability kept, tests not multiplied.** One test may verify several ACs:
   `@pytest.mark.ac("AC-ING-03", "AC-ING-04")`. An AC is covered when some test names it.
8. **Fast loop.** During red → green run only the tests of the seam being worked on
   (`pytest path -x --lf`). `make verify` at task end (G3), `make verify-integration` once per task
   or batch (D-0054).
9. **Existing tests are pruned gradually.** When a task touches a module, delete fake-based tests
   that a seam test now covers and note it in the task's Evidence. No big rewrite.

## Not changed

- Gates G3–G5, the Evaluator, D-0054 batching.
- `make verify` stays container-free and calls no paid API (FR-FND-09). That is why module
  behaviour tests live in `verify-integration`.
- Integration tests still use the owner's `enterpriserag` stack (D-0058).
- TDD is still not forced on trivial changes.

## Trade-offs

- Module behaviour is no longer checked by `make verify`; it needs the running stack. Feedback
  per cycle for service code is slower (DB round trips) but there is one test instead of two.
- Integration tests wipe the local stack's Postgres (D-0058). Running them more often makes this
  more painful. Option (needs owner decision, new dev dependency): `testcontainers` with a
  throwaway Postgres/Qdrant per test session, as careflow does. `TBD - Requires confirmation`.
- Port fakes still exist, but each must pass the same contract suite as the real adapter.

## Proposed record changes (applied only after approval)

### decisions.md: new row

```
| D-0071 | 2026-12-10 | Testing strategy: seam-first TDD (design docs/superpowers/specs/2026-12-10-seam-first-tdd-design.md). Tests are written red → green, one slice at a time, only at seams listed in the task's `Seams:` field and confirmed by the owner with the plan. Mock only external ports, time and randomness; never our own modules. Module behaviour is tested at the service/HTTP seam against real backing services (`verify-integration`); pure logic by unit tests (`verify`); each external port by one contract suite run against fake and real adapter. One test may verify several ACs (`@pytest.mark.ac(...)`); supersedes "tests per AC" reading of C-TST-1 and the "contract tests at every boundary" convention (now external ports only). Existing fake-based tests are pruned when their module is next touched. | sagar rana | [conventions](conventions.md), [constitution](constitution.md), [feature workflow](workflows/feature.md) |
```

### constitution.md, Testing

Replace C-TST-1 with:

> - **C-TST-1 MUST**: New or changed behaviour has automated tests at the task's agreed seams;
>   every AC it covers is named by at least one test (one test may name several ACs).

Add:

> - **C-TST-4 MUST**: Tests do not mock or fake the project's own modules; only external ports,
>   time and randomness are replaced, and every port fake passes that port's contract suite.

Note: the constitution is a rules doc, not append-only, but C-TST-1 changes a MUST, so it goes
through `workflows/change.md` with the D-0071 row as its approval.

### conventions.md, Testing (replaces the section)

> ## Testing
> - **Seam-first TDD** (D-0071): before writing tests, list the task's seams (`Seams:` in
>   `tasks.md`) with what each catches and misses. Then red → green, one test and the least code
>   per cycle. Refactor in review, not in the loop.
> - **Where tests go:** pure logic → unit tests, table-driven (`parametrize`), in `tests/unit/`.
>   Module behaviour → service or HTTP seam against real Postgres/Qdrant/Redis, in
>   `tests/integration/`. External ports → one contract suite per port in `tests/contract/`, run
>   against the fake (unit) and the real adapter (integration).
> - **Mocks:** only external APIs, time and randomness. Never fake our own services, repositories
>   or modules. No asserts on call counts or call order of internal code; no private-function
>   tests; check results through the seam, not by querying tables.
> - **Cases per behaviour:** happy path, permission denied, tenant isolation, failure.
> - **Traceability:** tests name the ACs they verify with `@pytest.mark.ac(...)` (several allowed)
>   or `ac_xxx_nn` in the name. BDD names (`given_when_then`) for multi-actor workflows.
> - **No duplicates:** a behaviour has one test at one seam. A unit test that repeats an
>   integration test of the same behaviour is deleted.
> - Layout: `backend/tests/unit/`, `integration/`, `contract/`, `eval/` (RAGAS/DeepEval).
> - Unit tests never call paid APIs or need containers (FR-FND-09).
> - Do not force TDD or BDD onto trivial changes.

### workflows/feature.md

- Planner role, append: "Lists each task's `Seams:` (seam: catches / misses); the owner confirms
  them with the plan."
- Developer role, replace "writes tests (AC IDs)" with: "writes tests red → green at the task's
  seams only (conventions, D-0071); removes fake-based tests its seam tests now cover."
- Evaluator role, add to "test validity": "tests sit at agreed seams, mock only external ports,
  no duplicate coverage of one behaviour."

### tasks.md template

Add a field under each task, next to `Covers:`:

```
  - Seams: ChunkingService.index_version (catches state + chunk count; misses Qdrant payload shape) · QdrantVectorStore port contract
```

`scripts/check-trace.py` does not read it; no script change needed. Optional later: make
`check-trace` require `Seams:` on new tasks.

### Optional, separate approval

- `testcontainers` dev dependency so `verify-integration` runs on throwaway containers instead of
  wiping the owner's stack (would supersede D-0058).
- Mark pruning candidates now: a one-off list of unit tests in `tests/unit/` that duplicate a
  `*_live.py` test, recorded as a TECHNICAL_DEBT item, pruned module by module.
