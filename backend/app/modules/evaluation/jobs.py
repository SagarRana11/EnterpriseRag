"""Arq wrapper for offline evaluation runs (MD-7). The agent and judge are wired by worker.py
into `ctx` (MD-5); this file only opens a session and calls the runner."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from arq import cron, func
from arq.jobs import Job, JobStatus
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.jobs import RetryLater, backoff_s, retryable
from app.modules.chunking.service import department_chunks
from app.modules.evaluation import service
from app.modules.evaluation.repository import EvaluationRepository, SqlEvaluationRepository
from app.modules.evaluation.runner import execute_run
from app.modules.evaluation.sweep import plan_online_sample, run_online_sample
from app.modules.evaluation.synth import generate

log = logging.getLogger(__name__)

RUN_JOB = "evaluation.run"
SYNTH_JOB = "evaluation.synth"
RUN_TIMEOUT_S = 4 * 3600  # 59 items x (turn + 2 judge calls) on a local LLM
RUN_MAX_TRIES = 3  # a killed worker re-runs the job; finished items are skipped (AC-EVL-06)
RUN_RETRY_BASE_S = 30
LOST_GRACE = timedelta(minutes=5)  # a new run is stored just before its job is queued
RESUME_WITHIN = timedelta(hours=24)  # later, answers from another day would mix into one score
INTERRUPTED = "interrupted"


def run_job_id(run_id: uuid.UUID) -> str:
    return f"eval-run:{run_id}"


@retryable
async def run_eval_job(ctx: dict[str, Any], run_id: str, tenant_id: str) -> None:
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        repo = SqlEvaluationRepository(session)
        run = await service.get_run(repo, uuid.UUID(tenant_id), uuid.UUID(run_id))
        try:
            await execute_run(
                repo,
                run,
                ctx["eval_agent"],
                ctx["eval_judge"],
                ctx["eval_concurrency"],
                ctx.get("eval_sink"),
            )
        except Exception as exc:
            await session.rollback()
            last_try = ctx.get("job_try", 1) >= RUN_MAX_TRIES
            log.warning(
                "eval_run_error",
                extra={"run_id": run_id, "cause": type(exc).__name__, "final": last_try},
            )
            if not last_try:
                # Arq re-queues only on Retry; the next try resumes from the checkpoints.
                delay = backoff_s(ctx.get("job_try", 1), RUN_RETRY_BASE_S)
                raise RetryLater(delay) from exc
            # The rollback expired `run`; reload it before the transition (MD-10).
            run = await service.get_run(repo, uuid.UUID(tenant_id), uuid.UUID(run_id))
            await service.fail_run(repo, run, type(exc).__name__)


async def recover_lost_runs(repo: EvaluationRepository, queue: Any, now: datetime) -> None:
    """FR-EVL-24: Arq drops a job that timed out or was cut off too often without calling it
    again, so its run would stay `running` for ever. Such a run resumes, or fails once it is old."""
    before = now - LOST_GRACE
    lost = {
        run.id
        for run in await repo.unfinished_runs(before)
        if await Job(run_job_id(run.id), queue).status() == JobStatus.not_found
    }
    if not lost:
        return
    # Read again: a job that ended normally in between stored its status before it left the queue.
    for run in await repo.unfinished_runs(before):
        if run.id not in lost:
            continue
        resume = run.created_at > now - RESUME_WITHIN
        log.warning("eval_run_lost", extra={"run_id": str(run.id), "resumed": resume})
        if resume:
            await queue.enqueue_job(
                RUN_JOB, str(run.id), str(run.tenant_id), _job_id=run_job_id(run.id)
            )
        else:
            await service.fail_run(repo, run, INTERRUPTED)


async def lost_runs_job(ctx: dict[str, Any]) -> None:
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        await recover_lost_runs(SqlEvaluationRepository(session), ctx["redis"], datetime.now(UTC))


async def synth_job(
    ctx: dict[str, Any],
    tenant_id: str,
    department_id: str,
    per_type: dict[str, int],
    user_id: str,
) -> int:
    """FR-EVL-16: drafts from indexed chunks of one department, stored `pending`."""
    tenant, dept = uuid.UUID(tenant_id), uuid.UUID(department_id)
    chunks = await department_chunks(ctx["chunk_store"], tenant, dept)
    drafts, failed = await generate(
        ctx["eval_synth_llm"], chunks, per_type, tenant, dept, uuid.UUID(user_id)
    )
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        stored = await service.store_drafts(SqlEvaluationRepository(session), drafts)
    log.info(
        "eval_synth_done",
        extra={
            "department_id": department_id,
            "chunks": len(chunks),
            "drafts": stored,
            "failed": failed,
        },
    )
    return stored


EVALUATION_FUNCTIONS = [
    func(synth_job, name=SYNTH_JOB, keep_result=0, timeout=3600, max_tries=1),
    func(run_eval_job, name=RUN_JOB, keep_result=0, timeout=RUN_TIMEOUT_S, max_tries=RUN_MAX_TRIES),
]


async def online_sweep_job(ctx: dict[str, Any]) -> None:
    """FR-EVL-14 (MD-8): sample finished knowledge turns and judge them, in the worker only."""
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        repo = SqlEvaluationRepository(session)
        plan = await plan_online_sample(repo, ctx["eval_turns"], ctx["eval_sample_rate"])
        sink = ctx.get("eval_sink")
        tracer = getattr(sink, "score_trace", None)
        await run_online_sample(repo, plan, ctx["eval_judge"], tracer)


def evaluation_cron(settings: Settings) -> list[Any]:
    lost_runs = cron(lost_runs_job, minute=set(range(7, 60, 10)), unique=True, timeout=60)
    minutes = settings.eval_online_sweep_minutes
    if settings.eval_online_sample_rate <= 0:
        return [lost_runs]
    # Offset 4 from the other sweeps; one run at a time.
    return [
        lost_runs,
        cron(
            online_sweep_job,
            minute=set(range(4 % minutes, 60, minutes)),
            unique=True,
            timeout=minutes * 60,
        ),
    ]
