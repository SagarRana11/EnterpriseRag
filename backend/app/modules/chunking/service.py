"""Public service interface of the chunking module (NFR-CHK-05). Other modules import only
this file and `schemas`."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

INDEX_JOB = "index_document"
UNINDEX_JOB = "unindex_document"


def index_job_id(document_id: uuid.UUID) -> str:
    # One queued index job per document: duplicate events collapse (NFR-CHK-02).
    return f"index:{document_id}"


def unindex_job_id(document_id: uuid.UUID) -> str:
    return f"unindex:{document_id}"


class Queue(Protocol):
    async def enqueue_job(self, function: str, *args: Any, _job_id: str | None = None) -> Any: ...


class ArqIndexNotifier:
    """`ingestion.service.IndexNotifier` backed by Arq (FR-CHK-01/02). `get_queue` opens the
    pool lazily, so the API still starts with Redis down (D-0025)."""

    def __init__(self, get_queue: Callable[[], Awaitable[Queue]]) -> None:
        self._get_queue = get_queue

    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        queue = await self._get_queue()
        await queue.enqueue_job(
            INDEX_JOB, str(tenant_id), str(document_id), _job_id=index_job_id(document_id)
        )

    async def document_deleted(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        queue = await self._get_queue()
        await queue.enqueue_job(
            UNINDEX_JOB, str(tenant_id), str(document_id), _job_id=unindex_job_id(document_id)
        )
