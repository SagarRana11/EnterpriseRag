# Plan: Evaluation (EVL)

## Technical approach
Fill the `evaluation` module, behind its `service.py` and `schemas.py` interface (MD-1):
- Pure `checks` for citation accuracy and refusal.
- A `judge` that sends JSON prompts through the existing `LLM` port, using an Ollama model built from `EVAL_JUDGE_MODEL`.
- An Arq-free `runner` that sends each item to the agent, then the checks, then the judge, then stores the result, with per-item checkpoints. A thin Arq wrapper runs it (MD-7).

Online sampling is a sweep: `plan_online_sample(repo, conversations, now)` builds the plan, then `run_online_sample` judges (MD-8). Synthetic drafts and promotion reuse the judge's LLM wiring with a drafting prompt. fintech-eval only calls the new API.

## Affected modules
- `evaluation`: new models, repository, service, api, jobs, sweep, judge, checks, runner and synth.
- `conversation`: new interface reads `list_recent_turns(tenant_id, since, limit)` and `owned_message(user, conversation_id, message_id)` returning question, answer, outcome and citations. Feedback storage lives in `evaluation`.
- `chunking`: new interface read `sample_chunks(tenant_id, department_id, limit)` from Qdrant payloads, for synthetic drafts.
- `agent`: none (uses `AgentService.run_turn`).
- `access`: none (uses `resolve_scope` and `audit` as today).
- `core/config.py`: the settings below. `main.py` and `worker.py` gain the router, jobs and cron.
- fintech-eval (external): the `answers` command.

## Architecture changes (ADR links)
None. Follows ADR-0001 (module boundaries) and ADR-0006 (module design rules).

## Database changes
Migration `0012_evaluation`:
- `golden_sets` (id, tenant_id, name, version, created_by, created_at; unique name+version)
- `golden_items` (set id, item_key, type, question, answer, evidence jsonb)
- `eval_runs` (id, golden set id, label, scope jsonb, status, error, summary jsonb, started_by, timestamps)
- `eval_results` (run id, item id, outcome, answer, citations jsonb, metrics jsonb, latency_ms; unique run+item for resume)
- `eval_online_scores` (message id, conversation id, faithfulness, citation_valid, reason, judged_at)
- `eval_online_mark` (tenant_id, last_seen_at)
- `eval_drafts` (id, department_id, type, question, answer, evidence jsonb, source_chunk, status, decided_by, decided_at, golden_set_id)
- `message_feedback` (message id, user id, rating, updated_at; unique message+user)

## API / contract changes
- `POST /admin/eval/golden-sets` (multipart JSONL plus name) and `GET /admin/eval/golden-sets`
- `POST /admin/eval/runs`, `GET /admin/eval/runs/{id}`, `GET /admin/eval/runs/{id}/report?format=json|md&baseline=<id>`
- `POST /admin/eval/drafts/generate`, `GET /admin/eval/drafts?status=`, `POST /admin/eval/drafts/{id}/decision`
- `POST /admin/eval/feedback/{message_id}/promote`
- `PUT /conversations/{cid}/messages/{mid}/feedback {rating: up|down}` (owner only)
- Settings: `EVAL_JUDGE_MODEL`, `EVAL_JUDGE_TIMEOUT_S`, `EVAL_RUN_CONCURRENCY`, `EVAL_GATE_MAX_DROP`, `EVAL_ONLINE_SAMPLE_RATE`, `EVAL_ONLINE_SWEEP_MINUTES`

## Integration points
- `agent.service.AgentService.run_turn`
- `access.service` (scope, audit)
- `conversation.service` (new reads)
- `chunking.service` (new read)
- `core/ai/llm.py` (`OllamaLLM`)
- `core/tracing` (Langfuse experiment)
- Prometheus registry
- frontend-sync (new routes for the frontend spec)

## Implementation sequence
1. Golden sets: models, migration, import, seed.
2. Checks and judge (pure plus LLM port), with fakes.
3. Runner, run job, status and resume.
4. Report, baseline, gate and Langfuse push.
5. Live run and judge agreement measurement.
6. Feedback and conversation reads.
7. Online sampling sweep and metrics.
8. Synthetic drafts, review and promotion.
9. fintech-eval `answers` command and docs (getting-started, .env.example).

## Testing strategy
- Unit tests for checks, judge parsing and error handling (MockTransport or a fake LLM), runner orchestration with fakes that fail at chosen steps (MD-11), lifecycle transitions, sweep plan, import validation, permissions and the gate.
- Integration tests (`make verify-integration`): migration, import and a run on a fake agent against real Postgres, feedback routes, draft flow.
- Live: one run on the fintech-eval corpus (AC-EVL-10) and judge agreement (AC-EVL-11), with evidence in tasks.

## Risks and trade-offs
- A lenient self-judge (same model family): NFR-EVL-03 gates trust in the judge metrics.
- Run time on a local LLM: concurrency setting plus resume.
- Synthetic draft quality from a 7B model: Admin review is mandatory (BR-EVL-01).
- Scope is large (all of step 15): tasks are split into batches B1–B4 so each can ship and be evaluated alone.
