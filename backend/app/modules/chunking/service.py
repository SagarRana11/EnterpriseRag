"""Public service interface of the chunking module (NFR-CHK-05). Other modules import only
this file and `schemas`."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.modules.chunking.indexer import CLEANUP_PENDING
from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.repository import ChunkingRepository, SqlChunkingRepository
from app.modules.chunking.schemas import IndexStatus
from app.modules.ingestion.schemas import IndexSummary, ReadyVersionRef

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


class ChunkIndexStatusReader:
    """`ingestion.service.IndexStatusReader` (FR-CHK-09). The cleanup-pending marker is an
    internal detail of an `indexed` document and is not an error, so it is not exposed."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def index_summary(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> IndexSummary | None:
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            state = await SqlChunkingRepository(session).state(tenant_id, document_id)
        if state is None:
            return None
        return IndexSummary(
            index_status=IndexStatus(state.status).value,
            indexed_version=state.indexed_version,
            chunk_count=state.chunk_count,
        )


class NoActiveVersionError(Exception):
    pass


class DocumentNotFoundError(LookupError):
    pass


class ReindexNotifier(Protocol):
    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None: ...


class DocumentLookup(Protocol):
    async def document_exists(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> bool: ...
    async def get_active_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ReadyVersionRef | None: ...


async def reindex(
    repo: ChunkingRepository,
    lookup: DocumentLookup,
    notifier: ReindexNotifier,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
) -> None:
    """FR-CHK-10: re-enqueue indexing of the active version with a fresh retry budget."""
    if not await lookup.document_exists(tenant_id, document_id):
        raise DocumentNotFoundError(document_id)
    if await lookup.get_active_version(tenant_id, document_id) is None:
        raise NoActiveVersionError(document_id)
    state = await repo.state_for_update(tenant_id, document_id)
    if state is None:
        state = ChunkIndexState(
            document_id=document_id, tenant_id=tenant_id, chunk_count=0, attempts=0
        )
        await repo.add(state)
    state.status = IndexStatus.PENDING
    state.attempts = 0
    # Force a full re-run even when the active version is already indexed.
    state.target_version_id = None
    if state.error != CLEANUP_PENDING:
        state.error = None
    await repo.commit()
    # If this enqueue fails the row stays `pending`; the sweep re-plans it (FR-CHK-11).
    await notifier.document_activated(tenant_id, document_id)
