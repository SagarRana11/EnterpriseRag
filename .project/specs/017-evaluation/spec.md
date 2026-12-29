# Spec: Evaluation

Feature code: EVL
Status: Approved
Approved by: sagar rana      Approved on: 2026-12-22
Related ADRs: ADR-0001, ADR-0006 · HLD: [hld.md](hld.md) · Decisions: D-0150, D-0151

## Objective
Deliver roadmap step 15 (Evaluation): the platform grades its own chat answers. It covers golden sets, offline runs with four answer metrics and a regression gate, online sampling of real turns, synthetic golden questions with Admin review, and thumbs feedback.

## Problem
fintech-eval measures retrieval only: whether the right chunk was found. Nothing measures whether the chat answer is correct, grounded in the cited chunks, cites the right source, or refuses when the documents hold no answer. A model, prompt or chunking change can therefore make answers worse without any signal. The `evaluation` module is an empty placeholder.

## Scope
1. Golden sets: import JSONL (fintech-eval format) into Postgres, versioned, seeded with `fintech-eval/golden/queries.jsonl`.
2. Offline runs: an Arq job asks each golden question through the agent and scores faithfulness, correctness, citation accuracy and refusal. Results go to Postgres, a report endpoint and Langfuse, with a baseline comparison and gate.
3. Online sampling: a share of finished knowledge turns is judged in the background for faithfulness and citation validity.
4. Synthetic golden questions: the LLM drafts questions from indexed chunks, and an Admin approves, edits or rejects each draft.
5. Feedback: thumbs up or down on assistant messages. An Admin can promote a thumbs-down turn to a draft.
6. fintech-eval `answers` command that starts a backend run and adds answer metrics to its report and gate.

## Non-scope
- Frontend screens (feedback buttons, review queue, run views): planned in the frontend repo.
- RAGAS and DeepEval (D-0150).
- Cloud judge models.
- Agent, retrieval or prompt changes made in response to results.
- Load or latency testing.

## Functional requirements
- FR-EVL-01: A Super Admin imports a golden set from JSONL lines `{id, type, question, answer, evidence[]}` (fintech-eval format) under a name. Each import of an existing name creates a new version; earlier versions stay readable and runs reference a version.
- FR-EVL-02: A seed step imports `fintech-eval/golden/queries.jsonl` as `fintech-risk-golden` v1 when that set does not exist.
- FR-EVL-03: A Super Admin starts a run with a golden-set version, departments (resolved by `access.service`, FR-ACC-05 rules) and a label. It returns `pending` with a run id; an Arq job executes it. Status moves `pending → running → done | failed` (MD-10).
- FR-EVL-04: For each item the job calls `AgentService.run_turn` as a fresh turn (no history or summary) with the run scope, and keeps the `done` event's outcome, answer and citations, including chunk text.
- FR-EVL-05: Faithfulness: the judge returns a score from 0 to 1 and a short reason for how far the answer's claims are supported by the cited chunk texts. It is skipped when the outcome is not `answered` or `partial`.
- FR-EVL-06: Correctness: the judge returns a score from 0 to 1 and a reason for how far the answer agrees with the golden `answer` (key facts present, nothing contradicting). It is skipped for unanswerable items.
- FR-EVL-07: Citation accuracy (exact, no LLM): 1 when at least one citation matches a grade-3 golden evidence entry by document (code prefix of title or filename) and section prefix, else 0. It is skipped for unanswerable items.
- FR-EVL-08: Refusal (exact): an unanswerable item passes when the outcome is `no_info`. An answerable item passes when the outcome is `answered` or `partial`.
- FR-EVL-09: Judge prompts give structured JSON through `LLM.complete_json`. The model is `EVAL_JUDGE_MODEL` (Ollama, default `qwen2.5:7b-instruct`). A judge failure stores the metric as `error` with the cause, and the item counts neither as pass nor fail.
- FR-EVL-10: A run stores one result per item (outcome, answer, citations, each metric's value and reason, latency) and a summary: the mean of each metric, overall and by question type, refusal pass rate, error count and p50/p95 turn latency.
- FR-EVL-11: The report endpoint returns the run as JSON or Markdown: summary, by-type table, failed items with reasons. With `baseline=<run id>` it adds the delta for each metric and a gate verdict.
- FR-EVL-12: Gate: fails when any answer metric mean drops by more than `EVAL_GATE_MAX_DROP` (default 0.05) against the baseline, or when any unanswerable item is answered.
- FR-EVL-13: Each finished run is pushed to Langfuse as an experiment run on a dataset named after the golden set, with per-item scores. A Langfuse failure never fails the run.
- FR-EVL-14: Online sampling: a cron sweep (MD-8) reads finished knowledge turns since its last mark through `conversation.service` and keeps a deterministic sample of `EVAL_ONLINE_SAMPLE_RATE` (default 0.1, by a hash of the message id). It judges faithfulness (FR-EVL-05) and citation validity: every `[n]` marker resolves to a stored citation.
- FR-EVL-15: Online scores are stored per message, attached to the turn's Langfuse trace when one exists, and exposed as Prometheus gauges (rolling mean) for Grafana.
- FR-EVL-16: Synthetic drafts: a Super Admin, or the Dept Admin of a department, starts generation `{department, per_type}`. A job picks indexed chunks of that department and drafts `{type, question, answer, evidence}` for types fact, paraphrase, table and unanswerable. Each draft is stored as `pending` with its source chunk.
- FR-EVL-17: A Super Admin, or the Dept Admin of the draft's department, approves (optionally edited), or rejects, a draft. Approved drafts are appended to a new version of the chosen golden set (FR-EVL-01 versioning).
- FR-EVL-18: Feedback: a chat user sets or changes a thumbs up or down on an assistant message in their own conversation. There is one rating per user and message. Rating someone else's message is 404.
- FR-EVL-19: A Super Admin promotes a thumbs-down message to a draft. The question is the user turn, the proposed answer is the assistant answer, and the evidence is the stored citations. It then follows FR-EVL-17.
- FR-EVL-20: fintech-eval `answers` command: starts a run through the API, polls until done, writes the answer metrics into `reports/latest.*` and, with `--gate`, applies FR-EVL-12 against the run id stored in its baseline.
- FR-EVL-21: A Super Admin lists the tenant's runs, newest first, each with its status, summary, golden-set name and version (amendment 2026-12-23, D-0165).
- FR-EVL-22: The thumbs-down queue shows each message's conversation and whether it already has a draft. A Super Admin reads the question and answer of one thumbs-down message at a time, and each read is audited like any other admin chat read (FR-ACC-18) (D-0165).
- FR-EVL-23: Whoever may review drafts (FR-EVL-17) lists the names of golden sets, without their items or runs, to choose where an approved draft goes (D-0165).
- FR-EVL-24: A worker sweep every 10 minutes finds runs that are `pending` or `running` while their job no longer exists. A run younger than 24 hours is queued again and resumes from its stored results; an older one becomes `failed` with the error `interrupted` (amendment 2026-12-29, D-0203).

## Non-functional requirements
- NFR-EVL-01: Online evaluation adds no work to the chat request path. Sampling and judging run only in the worker.
- NFR-EVL-02: Offline run concurrency is `EVAL_RUN_CONCURRENCY` (default 1), so a local LLM is not overloaded. A 59-item run finishes within `INDEX_TIMEOUT_S`-style job limits through per-item checkpoints: a restarted job resumes and skips finished items.
- NFR-EVL-03: Judge reliability: on a hand-labelled set of 20 answers, judge verdicts (score ≥ 0.5 counts as pass) agree with the labels on at least 80%. Until this holds, the gate reports judge metrics but fails only on the exact metrics.
- NFR-EVL-04: Logs and metrics carry ids, counts and scores, never question, answer or chunk text (NFR-RET-04). Text is stored in Postgres and Langfuse only.

## Business rules
- BR-EVL-01: Only approved items are part of a golden set. Drafts never affect runs.
- BR-EVL-02: A run's results are immutable once `done`. A new run is the only way to re-score.
- BR-EVL-03: Offline runs execute as the starting Super Admin with the chosen scope, and every run is audited as a cross-department read when it covers departments beyond the Admin's own (BR-ACC-04).
- BR-EVL-04: The judge runs on local Ollama only, so no golden, answer or chunk text leaves the host.

## User scenarios
- Given the seeded `fintech-risk-golden` v1, when the Super Admin starts a run on the Risk department, then the run reaches `done` and the report shows the four metrics, the by-type table and failed items.
- Given a baseline run, when a run after a model change drops correctness by 0.08, then the report's gate verdict is fail and names correctness.
- Given an unanswerable golden item, when the agent returns `answered`, then refusal fails for that item and the gate fails.
- Given sample rate 0.1 and 100 finished knowledge turns, when the sweep runs, then about 10 turns get online scores and chat latency is unchanged.
- Given a Dept Admin of Risk, when they generate drafts for Risk and approve two, then those two appear in a new version of the chosen golden set.
- Given a user's assistant message, when they rate it thumbs-down, then the rating is stored, and a Super Admin can promote it to a draft.

## Edge cases
- Golden JSONL with a duplicate `id`, a missing field or an unknown type: the import is rejected with the line number. Nothing is stored.
- The agent returns `retrieval_unavailable` or `llm_unavailable`: the item is stored with that outcome, the metrics are `error`, and the error count is shown.
- A run's departments no longer exist or are no longer visible: 403 at start (FR-ACC-12).
- A worker restarts mid-run: the job resumes at the first unfinished item (NFR-EVL-02).
- Online sweep with no new turns: no work, the mark is unchanged.
- Feedback on a deleted conversation: 404.
- A draft whose source chunk was re-indexed or deleted: still reviewable, marked `stale`.

## Error handling
- Judge call failure, timeout or bad JSON: the metric is `error` with the cause class. One retry is done inside the run budget.
- Langfuse push failure: logged, and the run stays `done`.
- Job crash: Arq retries (`core.jobs.retryable`). After the retry budget the run is `failed` with the error.
- Invalid import or request bodies: 422 with field errors.

## Security and permissions
- Golden sets, runs, reports and promotion: Super Admin only (default; Dept Admin access TBD - Requires confirmation).
- Draft generation and review: Super Admin, or the Dept Admin of the draft's department.
- Feedback: the owner of the conversation only.
- Golden, answer and chunk text are stored in Postgres and Langfuse, the same places conversations already are. They are never logged (NFR-EVL-04).
- The judge is local only (BR-EVL-04).

## Acceptance criteria
- AC-EVL-01: Importing the fintech-eval JSONL creates `fintech-risk-golden` v1 with 59 items. Re-importing creates v2. A malformed line is rejected with its line number.
- AC-EVL-02: A run on a fake agent and a fake judge stores 59 results and a summary. The four metrics match hand-computed values for chosen items.
- AC-EVL-03: Citation accuracy and refusal are exact: unit tests cover a match, a section-prefix match, a wrong document, `no_info` on an unanswerable item, and `answered` on an unanswerable item.
- AC-EVL-04: A judge failure stores `error` and is excluded from the means. The error count is in the summary.
- AC-EVL-05: The report with a baseline shows deltas. The gate fails on a drop of more than 0.05 or on one answered unanswerable item, and passes otherwise.
- AC-EVL-06: A killed and restarted run job resumes and finishes without duplicate results.
- AC-EVL-07: The online sweep plan picks the deterministic sample for a fixed set of message ids and skips non-knowledge turns. The chat request path has no evaluation call (test asserts).
- AC-EVL-08: Draft generation stores `pending` drafts per requested type. Approving with edits appends to a new golden version, and rejecting does not. A Dept Admin of another department gets 403.
- AC-EVL-09: Feedback is set, changed and read back by the owner. Another user gets 404. Promotion creates a draft with the question, answer and citations.
- AC-EVL-10: A live run on the indexed fintech-eval corpus finishes, the Langfuse experiment shows per-item scores, and fintech-eval `answers --gate` reads the result.
- AC-EVL-11: Judge agreement on the 20 hand-labelled answers is measured and recorded (NFR-EVL-03).
- AC-EVL-12: Runs are listed newest first with golden-set name and version. Another tenant sees none, and a non-admin gets 403.
- AC-EVL-13: The queue carries no question or answer text. Reading one message returns both and writes one `admin_chat_read` audit event. A message without a thumbs-down is 404. After promotion the message shows as promoted.
- AC-EVL-14: A Super Admin and a Dept Admin get the golden-set names. Other users get 403.
- AC-EVL-15: A run without a job resumes within 24 hours and fails after that. A run whose job is waiting or working, or that has just finished, is left alone.

## Dependencies
- Specs 008/009 (agent `run_turn`, `Outcome`, citations), 013 (access scope), 004/016 (indexed chunks), 007 (Langfuse tracing).
- Local Ollama with `EVAL_JUDGE_MODEL` pulled.
- No new Python dependency.

## Open questions
- Dept Admin access to golden sets and runs for their own departments: TBD - Requires confirmation (default Super Admin only).
- Retention of feedback and online scores when a conversation is deleted or reaches the 90-day retention (roadmap step 17): TBD - Requires confirmation (default: deleted with the message).
- Which 20 answers form the judge agreement set, and who labels them: TBD - Requires confirmation (default: the owner labels 20 answers from the first live run).
