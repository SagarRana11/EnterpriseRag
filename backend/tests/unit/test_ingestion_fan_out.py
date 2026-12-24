"""One document event reaches every derived store (specs 018, 019)."""

import uuid

import pytest

from app.modules.ingestion.service import FanOutNotifier, NullNotifier
from app.modules.tables.service import TABLES_JOB, ArqTablesNotifier
from tests.unit.auth_fakes import sync

T, D = uuid.uuid4(), uuid.uuid4()


class Queue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, tuple[object, ...], str | None]] = []

    async def enqueue_job(
        self,
        function: str,
        *args: object,
        _job_id: str | None = None,
        _queue_name: str | None = None,
    ) -> None:
        self.jobs.append((function, args, _job_id))


class Down(NullNotifier):
    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        raise ConnectionError


@sync
async def test_fr_tsq_01_every_event_queues_a_tables_job_with_its_own_id() -> None:
    queue = Queue()

    async def get() -> Queue:
        return queue

    n = FanOutNotifier(NullNotifier(), ArqTablesNotifier(get))
    await n.document_activated(T, D)
    await n.document_retagged(T, D)
    await n.document_deleted(T, D)
    assert [(f, a) for f, a, _ in queue.jobs] == [(TABLES_JOB, (str(T), str(D)))] * 3
    assert len({job_id for *_, job_id in queue.jobs}) == 3


@sync
async def test_a_target_that_fails_does_not_stop_the_others() -> None:
    queue = Queue()

    async def get() -> Queue:
        return queue

    with pytest.raises(ConnectionError):
        await FanOutNotifier(Down(), ArqTablesNotifier(get)).document_activated(T, D)
    assert len(queue.jobs) == 1
