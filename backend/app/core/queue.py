from typing import Any, Literal

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.jobs import Job, JobStatus
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.core.config import Settings
from app.core.jobs import ping

PING_JOB = ping.__name__


def redis_settings(settings: Settings) -> RedisSettings:
    return RedisSettings.from_dsn(settings.redis_url)


async def create_queue(settings: Settings) -> ArqRedis:
    return await create_pool(redis_settings(settings))


async def enqueue_ping(queue: ArqRedis) -> str:
    """Enqueue the worker liveness job (FR-FND-05); returns the job id."""
    job = await queue.enqueue_job(PING_JOB)
    if job is None:
        raise RuntimeError("ping job was not enqueued")
    return job.job_id


async def get_queue(request: Request) -> ArqRedis:
    return await queue_from_state(request.app.state)


async def queue_from_state(state: Any) -> ArqRedis:
    # Lazy so the API starts with Redis down and /health can report it (D-0025).
    async with state.queue_lock:
        if getattr(state, "queue", None) is None:
            state.queue = await create_queue(state.settings)
    queue: ArqRedis = state.queue
    return queue


async def close_queue(state: object) -> None:
    queue: ArqRedis | None = getattr(state, "queue", None)
    if queue is not None:
        await queue.aclose()


def require_non_prod(request: Request) -> None:
    # Hidden in prod (D-0025); main.py adds the Admin guard (FR-AUTH-14).
    if request.app.state.settings.app_env not in {"local", "dev", "test"}:
        raise HTTPException(status_code=404)


class EnqueuedJob(BaseModel):
    job_id: str


class JobResult(BaseModel):
    status: Literal["deferred", "queued", "in_progress", "complete", "failed", "not_found"]
    result: str | None = None


router = APIRouter(prefix="/internal/jobs", tags=["jobs"], dependencies=[Depends(require_non_prod)])


@router.post("/ping", response_model=EnqueuedJob, status_code=202)
async def post_ping(queue: ArqRedis = Depends(get_queue)) -> EnqueuedJob:  # noqa: B008  # FastAPI DI idiom
    return EnqueuedJob(job_id=await enqueue_ping(queue))


@router.get("/{job_id}", response_model=JobResult)
async def get_job(job_id: str, queue: ArqRedis = Depends(get_queue)) -> JobResult:  # noqa: B008  # FastAPI DI idiom
    job = Job(job_id, queue, _queue_name=queue.default_queue_name)
    status = await job.status()
    if status != JobStatus.complete:
        return JobResult(status=status.value)
    info = await job.result_info()
    if info is None or not info.success:
        return JobResult(status="failed")  # error detail stays in worker logs
    return JobResult(status="complete", result=str(info.result))
