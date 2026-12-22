# HLD: Evaluation (EVL)

Spec: [spec.md](spec.md) (Approved) · Plan: [plan.md](plan.md) · Diagram: [hld.html](hld.html)
Roadmap step 15 (Evaluation: golden set, offline + online, feedback), all of it. Interview: D-0150.

## Concept
Today fintech-eval stops at retrieval: it checks that the right chunk was found, never whether the chat answer is right. This spec fills the empty `evaluation` module so the platform can grade its own answers:

- **Offline runs**: a Super Admin starts a run over a golden set. A worker job asks each question through the real agent and scores the answer.
- **Four metrics**:
  - **faithfulness**: every claim is supported by the cited chunks
  - **correctness**: the answer agrees with the golden answer
  - **citation accuracy**: cites the golden evidence document and section (exact check, no LLM)
  - **refusal**: says "no information" on unanswerable questions and answers the rest (exact check on the agent outcome)
- **Online sampling**: a share of real knowledge turns is judged in the background for faithfulness and citation validity. Real turns have no golden answer to compare against.
- **Synthetic golden set**: the local LLM drafts questions from indexed chunks, and an Admin approves, edits or rejects each draft.
- **Feedback**: thumbs up or down on assistant messages. An Admin can promote a thumbs-down turn to a golden question candidate.
- **Judge**: the judge is a local Ollama model (`EVAL_JUDGE_MODEL`, default `qwen2.5:7b-instruct`) with short structured-JSON prompts written for this project. No RAGAS or DeepEval (owner choice: they are unreliable with 7B local models).
- **Seed**: the fintech-eval golden set (59 questions) is the first golden set.

## Architecture
- **Module `evaluation`** (new content; interface `service.py` + `schemas.py`, C-ARCH-1). It owns golden sets, golden items, synthetic drafts, eval runs, eval results, online scores and feedback (Postgres).
  - `judge` (internal): faithfulness and correctness prompts through the `LLM` port (`core/ai/llm.py`, C-ARCH-3). The model is built from `EVAL_JUDGE_MODEL`. The prompts give a JSON verdict, a score from 0 to 1 and a short reason. If a judge call fails, that metric is recorded as `error`. It never counts as a pass or a fail.
  - `checks` (internal, pure): citation accuracy against golden evidence (document code, title or filename plus a section prefix) and refusal from `Outcome`.
  - `runner` (internal, Arq-free, MD-7): for each item it calls the agent, then the checks, then the judge, then stores the result.
- **Seams it uses**:
  - `agent.service.AgentService.run_turn`: a fresh turn, with no memory and the scope of the triggering Super Admin and the chosen departments. The `done` event gives the outcome, the answer and the citations, including chunk text.
  - `conversation.service`: to read finished assistant messages for online sampling and feedback ownership. It needs a new read method, `list_recent_turns(since, limit)`, and an owner check.
  - `access.service`: to resolve the run scope.
  - `chunking.service` / `retrieval.service`: to read indexed chunks per department for synthetic drafts. It needs a new read method that pages through chunks per department.
- **Jobs and sweeps** (MD-7, MD-8):
  - `eval_run_job` runs one offline run with bounded concurrency (setting, default 1, local LLM).
  - `online_sample_sweep` (cron) plans which finished knowledge turns since the last sweep fall into the sample (`EVAL_ONLINE_SAMPLE_RATE`, default 0.1), then judges them in the background. It never touches the chat path.
  - `synth_draft_job` drafts N questions per department and type from indexed chunks.
- **State** (MD-10): a run goes `pending → running → done | failed`, with the evaluation module as the only writer. A draft goes `pending → approved | rejected`. An approved draft becomes a golden item in a new golden-set version.
- **API** (all under `/admin/eval`, Super Admin unless noted):
  - golden-set import (JSONL in the fintech-eval format) and list
  - start a run, run status, run report (JSON and Markdown, like fintech-eval's `latest.md`), compare against a baseline
  - draft list and decide (Super Admin or the Dept Admin of the draft's department)
  - `POST /conversations/{id}/messages/{mid}/feedback` for any chat user on their own assistant message
- **Langfuse**: each offline run is pushed as an experiment run on a dataset named after the golden set, with per-question scores. Online scores attach to the sampled turn's trace.
- **fintech-eval**: gets a thin `answers` command that starts a backend run, polls it and adds the answer metrics to its report and `--gate`.

## Data flow
1. **Seed**: a migration or a seed command imports `fintech-eval/golden/queries.jsonl` as golden set `fintech-risk-golden` version 1.
2. **Offline**: `POST /admin/eval/runs {golden_set, departments, label}` creates a run (`pending`) and enqueues `eval_run_job`. For each item the job:
   - calls `run_turn` and collects the `done` event
   - runs the checks: citation accuracy, and refusal (the outcome must be `no_info` for unanswerable questions)
   - judges faithfulness from the answer and the cited chunk texts, and correctness from the answer and the golden answer
   - stores an `eval_result` row
   When all items are done it stores the summary and the run goes to `done`. The report endpoint renders it.
3. **Gate**: the run report compares against a chosen baseline run. It fails on a drop over 0.05 in any answer metric, or on any answered unanswerable question.
4. **Online**: the cron sweep reads recent finished knowledge turns through `conversation.service`, keeps the sampled share and judges them. Scores go to `eval_online_scores` and the turn's Langfuse trace. A Grafana panel shows the rolling means.
5. **Synthetic**: `POST /admin/eval/drafts:generate {department, per_type}` runs `synth_draft_job`. It picks chunks and drafts question, answer, evidence span and type. Drafts are `pending`, and an Admin decides them. Approved drafts are appended to a new golden-set version.
6. **Feedback**: a thumbs up or down is stored per message (one per user and message, changeable). An Admin can promote a thumbs-down message to a draft carrying the question, the answer as a proposed golden answer and the citations as evidence.

## Key decisions
- Backend module, not a fintech-eval script: results, history and review need storage and roles (owner choice).
- Judge prompts written for this project on local Ollama, rather than RAGAS or DeepEval, so there are no new dependencies and it works with 7B models (owner choice).
- All four metrics, two of them exact checks so an unreliable judge only affects the LLM metrics.
- Answer metrics join the gate with their own threshold of 0.05 (answers vary more than retrieval), and any answered unanswerable question fails.
- Online judging is sampled and runs in a background sweep, so chat latency and LLM load stay bounded.
- Synthetic drafts always need Admin approval. Feedback is thumbs only.
- Rejected: a synchronous run API (times out with a local LLM), judging 100% of turns (doubles LLM load), and auto-approving drafts (drift into the golden set).

## Risks and open questions
- The judge uses the same 7B model family as the chat model, so it may grade its own style leniently. A labelled agreement check on about 20 answers is planned before the gate is trusted.
- Run time: 59 questions × (agent turn plus 2 judge calls) on a Mac takes about 30–60 minutes. Concurrency is a setting.
- Feedback and online scores reference conversation messages, so deletion and retention follow the conversation's (90-day retention job, roadmap step 17): TBD - Requires confirmation.
- Golden-set access: whether Dept Admins can import or run sets for their own departments: TBD - Requires confirmation (default Super Admin only).
- Frontend (feedback buttons, review queue, run views) is planned in the frontend repo (D-0126 pattern), not here.
