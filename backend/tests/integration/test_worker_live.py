"""AC-FND-05 against real Redis. Needs the stack up; run with `-m integration`."""

import asyncio
import uuid
from typing import Any

import pytest
from arq import Worker, create_pool
from arq.worker import func
from fastapi.testclient import TestClient
from redis.exceptions import ResponseError

from app.core import queue as queue_mod
from app.core.jobs import graph_queue, index_queue
from tests.integration.test_auth_schema_live import migrated
from tests.integration.test_ingestion_upload_live import EMAIL, PASSWORD

__all__ = ["migrated"]

pytestmark = pytest.mark.integration


def _run_worker(queue_name: str) -> None:
    from app.worker import WorkerSettings

    opts: dict[str, Any] = {k: v for k, v in vars(WorkerSettings).items() if not k.startswith("_")}

    async def run() -> None:
        worker = Worker(**opts, queue_name=queue_name, burst=True, handle_signals=False)
        try:
            await worker.main()
        finally:
            await worker.close()

    asyncio.run(run())


def test_ac_fnd_05_api_enqueues_worker_executes_api_reads_result(
    monkeypatch: pytest.MonkeyPatch, migrated: None
) -> None:
    # Isolated queue so a running dev worker cannot take the job.
    queue_name = f"test:{uuid.uuid4()}"
    real_create = queue_mod.create_queue

    async def create_isolated(settings: Any) -> Any:
        q = await real_create(settings)
        q.default_queue_name = queue_name
        return q

    monkeypatch.setattr(queue_mod, "create_queue", create_isolated)
    # /internal/jobs requires an Admin JWT since D-0033 (TD-0024).
    monkeypatch.setenv("ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", PASSWORD)
    from app.main import app

    with TestClient(app) as client:
        login = client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        resp = client.post("/internal/jobs/ping")
        assert resp.status_code == 202, resp.text
        job_id = resp.json()["job_id"]
        assert client.get(f"/internal/jobs/{job_id}").json()["status"] == "queued"

        _run_worker(queue_name)

        resp = client.get(f"/internal/jobs/{job_id}")
    assert resp.json() == {"status": "complete", "result": "pong"}


@pytest.mark.parametrize("breaks", [False, True])
def test_ac_chk_15_indexing_runs_while_parse_jobs_wait(
    monkeypatch: pytest.MonkeyPatch, breaks: bool
) -> None:
    """One process serves all queues: an index job sent last finishes while parse jobs still
    wait, and one broken worker ends the process."""
    from app import worker

    done: list[str] = []

    async def parse(ctx: dict[str, Any], n: int) -> None:
        await asyncio.sleep(0.3)
        done.append(f"parse {n}")

    async def index(ctx: dict[str, Any]) -> None:
        done.append("index")

    async def startup(ctx: dict[str, Any]) -> None:
        ctx["started"] = ctx.get("started", 0) + 1
        assert ctx["started"] == 1  # models are loaded once for all queues

    async def shutdown(ctx: dict[str, Any]) -> None:
        done.append("shutdown")

    monkeypatch.setattr(worker, "startup", startup)
    monkeypatch.setattr(worker, "shutdown", shutdown)
    monkeypatch.setattr(worker.WorkerSettings, "functions", [func(parse, name="parse")])
    monkeypatch.setattr(worker.WorkerSettings, "cron_jobs", [])
    monkeypatch.setattr(worker.IndexWorkerSettings, "functions", [func(index, name="index")])
    monkeypatch.setattr(worker.IndexWorkerSettings, "cron_jobs", [])
    monkeypatch.setattr(worker.GraphWorkerSettings, "cron_jobs", [])

    async def run() -> None:
        pool = await create_pool(worker.WorkerSettings.redis_settings)
        pool.default_queue_name = f"test:{uuid.uuid4()}"
        queues = (pool.default_queue_name, index_queue(pool))
        try:
            for n in range(4):
                await pool.enqueue_job("parse", n)
            if breaks:
                await pool.set(queues[1], "not a queue")
                with pytest.raises(ResponseError):
                    await asyncio.wait_for(worker.run_worker(pool), 10)
                assert await pool.zcard(queues[0]) > 0  # unfinished jobs stay queued
                return
            await pool.enqueue_job("index", _queue_name=queues[1])
            await asyncio.wait_for(worker.run_worker(pool, burst=True), 20)
        finally:
            await pool.delete(*queues)
            await pool.aclose()

    asyncio.run(run())
    assert done[-1] == "shutdown"
    if not breaks:
        assert done.index("index") <= 1
        assert done[:-1].count("index") == 1 and len(done) == 6


def test_ac_grf_10_parsing_and_indexing_run_while_a_graph_job_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The graph job ends only when a parse and an index job sent after it have finished."""
    from app import worker

    done: list[str] = []
    both = asyncio.Event()

    def quick(name: str) -> Any:
        async def job(ctx: dict[str, Any]) -> None:
            done.append(name)
            if {"parse", "index"} <= set(done):
                both.set()

        return func(job, name=name)

    async def graph(ctx: dict[str, Any]) -> None:
        done.append("graph started")
        await ctx["redis"].enqueue_job("parse")
        await ctx["redis"].enqueue_job("index", _queue_name=index_queue(ctx["redis"]))
        await asyncio.wait_for(both.wait(), 10)
        done.append("graph finished")

    async def nothing(ctx: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(worker, "startup", nothing)
    monkeypatch.setattr(worker, "shutdown", nothing)
    for cls, job in (
        (worker.WorkerSettings, quick("parse")),
        (worker.IndexWorkerSettings, quick("index")),
        (worker.GraphWorkerSettings, func(graph, name="graph")),
    ):
        monkeypatch.setattr(cls, "functions", [job])
        monkeypatch.setattr(cls, "cron_jobs", [])

    async def run() -> None:
        pool = await create_pool(worker.WorkerSettings.redis_settings)
        pool.default_queue_name = f"test:{uuid.uuid4()}"
        queues = (pool.default_queue_name, index_queue(pool), graph_queue(pool))
        task = asyncio.create_task(worker.run_worker(pool))
        try:
            await pool.enqueue_job("graph", _queue_name=queues[2])
            async with asyncio.timeout(20):
                while "graph finished" not in done and not task.done():
                    await asyncio.sleep(0.05)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await pool.delete(*queues)
            await pool.aclose()

    asyncio.run(run())
    assert done[0] == "graph started" and done[-1] == "graph finished"
    assert sorted(done[1:-1]) == ["index", "parse"]
