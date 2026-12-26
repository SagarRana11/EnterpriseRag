"""AC-GRF-10: every graph job is sent to the graph queue."""

import asyncio
import uuid
from typing import Any

from app.modules.graphrag.service import (
    GRAPH_BACKFILL_JOB,
    GRAPH_DEPARTMENT_JOB,
    GRAPH_JOB,
    ArqGraphNotifier,
    queue_backfill,
    queue_department,
)


class RecordingQueue:
    default_queue_name = "main"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str | None]] = []

    async def enqueue_job(
        self,
        function: str,
        *args: Any,
        _job_id: str | None = None,
        _queue_name: str | None = None,
    ) -> None:
        self.sent.append((function, _queue_name))


def test_ac_grf_10_graph_jobs_go_to_the_graph_queue() -> None:
    queue = RecordingQueue()

    async def get() -> RecordingQueue:
        return queue

    async def run() -> None:
        ids = uuid.uuid4(), uuid.uuid4()
        notifier = ArqGraphNotifier(get)
        await notifier.indexed(*ids)
        await notifier.document_deleted(*ids)
        await notifier.document_retagged(*ids)
        await queue_backfill(queue)
        await queue_department(queue, *ids)

    asyncio.run(run())
    jobs = [GRAPH_JOB] * 3 + [GRAPH_BACKFILL_JOB, GRAPH_DEPARTMENT_JOB]
    assert queue.sent == [(job, "main:graph") for job in jobs]
