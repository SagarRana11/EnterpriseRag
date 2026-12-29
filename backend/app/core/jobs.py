"""Shared job runtime for module jobs (D-0070): the retry signal, backoff policy and the
translation to Arq. Module logic raises `RetryLater` and stays free of Arq."""

from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from functools import wraps
from typing import Any

from arq import Retry
from arq.constants import default_queue_name
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

LOCK_BUSY_DEFER_S = 15


def index_queue(queue: Any) -> str:
    """D-0175: name of the queue that makes parsed documents searchable. Apart from the main
    queue, so waiting parse jobs never hold it up. `queue` is the pool the job is sent with; its
    default queue is the main one."""
    return f"{getattr(queue, 'default_queue_name', default_queue_name)}:index"


def graph_queue(queue: Any) -> str:
    """D-0183: name of the queue for graph work. One batch can take many minutes, so it never
    shares a queue with parsing or indexing."""
    return f"{getattr(queue, 'default_queue_name', default_queue_name)}:graph"


class RetryLater(Exception):  # noqa: N818  # a signal, not an error
    def __init__(self, defer_s: float) -> None:
        super().__init__(f"retry in {defer_s}s")
        self.defer_s = defer_s


def backoff_s(attempt: int, base_s: float) -> float:
    """Exponential delay before retry number `attempt` (1-based): base, 2x, 4x, ..."""
    return float(base_s * 2 ** (attempt - 1))


def retryable[**P, R](
    fn: Callable[P, Coroutine[Any, Any, R]],
) -> Callable[P, Coroutine[Any, Any, R]]:
    """Arq job wrapper: `RetryLater` from module logic becomes `arq.Retry`."""

    @wraps(fn)
    async def job(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await fn(*args, **kwargs)
        except RetryLater as retry:
            raise Retry(defer=retry.defer_s) from None

    return job


@asynccontextmanager
async def document_lock(engine: AsyncEngine, name: str, document_id: str) -> AsyncIterator[None]:
    """One job per (name, document) at a time: a Postgres advisory lock held on its own
    connection for the whole job, released if the worker dies. Busy: the job is retried."""
    async with engine.connect() as conn:
        key = {"k": f"{name}:{document_id}"}
        got = await conn.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), key)
        await conn.commit()  # the lock belongs to the connection, not to a transaction
        if not got:
            raise Retry(defer=LOCK_BUSY_DEFER_S)
        try:
            yield
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), key)
            await conn.commit()


async def ping(ctx: dict[str, Any]) -> str:
    """Worker liveness job (FR-FND-05)."""
    return "pong"
