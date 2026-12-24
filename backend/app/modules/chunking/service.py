"""Public service interface of the chunking module (NFR-CHK-05). Other modules import only
this file and `schemas`."""

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol

from pydantic import ValidationError
from qdrant_client import AsyncQdrantClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.ai.sparse import SparseVector
from app.core.config import Settings
from app.core.jobs import index_queue
from app.modules.access.schemas import ScopeEntry
from app.modules.chunking.indexer import CLEANUP_PENDING
from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.repository import ChunkingRepository, SqlChunkingRepository
from app.modules.chunking.schemas import (
    ChunkList,
    ChunkPayload,
    ChunkView,
    DocumentPassages,
    IndexStatus,
    PassageText,
)
from app.modules.chunking.vectorstore import QdrantStore, VectorStore, VectorStoreUnavailable
from app.modules.ingestion.schemas import IndexSummary, ReadyVersionRef
from app.modules.retrieval.schemas import IndexedChunk, IndexHit, SearchFilters
from app.modules.retrieval.service import SearchUnavailable

logger = logging.getLogger(__name__)

INDEX_JOB = "index_document"
UNINDEX_JOB = "unindex_document"
RETAG_JOB = "retag_document"
MIGRATE_JOB = "migrate_legacy_chunks"


def index_job_id(document_id: uuid.UUID) -> str:
    # One queued index job per document: duplicate events collapse (NFR-CHK-02).
    return f"index:{document_id}"


def unindex_job_id(document_id: uuid.UUID) -> str:
    return f"unindex:{document_id}"


def retag_job_id(document_id: uuid.UUID) -> str:
    # A new id per change. With one fixed id, Arq drops a change that arrives while the
    # previous one is running, and the chunks would stay under the older tags. Each job
    # applies the document's latest tags, so extra jobs are harmless.
    return f"retag:{document_id}:{uuid.uuid4().hex}"


class Queue(Protocol):
    async def enqueue_job(
        self,
        function: str,
        *args: Any,
        _job_id: str | None = None,
        _queue_name: str | None = None,
    ) -> Any: ...


class ArqIndexNotifier:
    """`ingestion.service.IndexNotifier` backed by Arq (FR-CHK-01/02). `get_queue` opens the
    pool lazily, so the API still starts with Redis down (D-0025)."""

    def __init__(self, get_queue: Callable[[], Awaitable[Queue]]) -> None:
        self._get_queue = get_queue

    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        queue = await self._get_queue()
        await queue.enqueue_job(
            INDEX_JOB,
            str(tenant_id),
            str(document_id),
            _job_id=index_job_id(document_id),
            _queue_name=index_queue(queue),
        )

    async def document_deleted(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        queue = await self._get_queue()
        await queue.enqueue_job(
            UNINDEX_JOB,
            str(tenant_id),
            str(document_id),
            _job_id=unindex_job_id(document_id),
            _queue_name=index_queue(queue),
        )

    async def document_retagged(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        queue = await self._get_queue()
        await queue.enqueue_job(
            RETAG_JOB,
            str(tenant_id),
            str(document_id),
            _job_id=retag_job_id(document_id),
            _queue_name=index_queue(queue),
        )


class ChunkIndexStatusReader:
    """`ingestion.service.IndexStatusReader` (FR-CHK-09, FR-CHK-18). The cleanup-pending
    marker is an internal detail of an `indexed` document and is not an error, so it is not
    exposed."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def index_summaries(
        self, tenant_id: uuid.UUID, document_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, IndexSummary]:
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            states = await SqlChunkingRepository(session).states(tenant_id, document_ids)
        return {
            state.document_id: IndexSummary(
                index_status=IndexStatus(state.status).value,
                indexed_version=state.indexed_version,
                chunk_count=state.chunk_count,
            )
            for state in states
        }


class ChunksUnavailable(Exception):  # noqa: N818
    pass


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


async def indexed_chunks(
    repo: ChunkingRepository,
    store: VectorStore,
    lookup: DocumentLookup,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
) -> ChunkList:
    """FR-CHK-16: the chunks of the indexed version, the ones retrieval searches."""
    if not await lookup.document_exists(tenant_id, document_id):
        raise DocumentNotFoundError(document_id)
    state = await repo.state(tenant_id, document_id)
    if state is None or state.indexed_version_id is None:
        status = IndexStatus(state.status) if state else None
        return ChunkList(index_status=status, version_id=None, version=None, chunks=[])
    payloads = await store.payloads(tenant_id, document_id, state.indexed_version_id)
    return ChunkList(
        index_status=IndexStatus(state.status),
        version_id=state.indexed_version_id,
        version=state.indexed_version,
        chunks=[ChunkView.model_validate(p.model_dump()) for p in payloads],
    )


class ChunkReader:
    """Spec 019: the passages of a document's indexed version, for modules that build on them."""

    def __init__(self, engine: AsyncEngine, store: VectorStore) -> None:
        self._engine = engine
        self._store = store

    async def indexed_at(self, tenant_id: uuid.UUID) -> dict[uuid.UUID, datetime]:
        """Changes whenever a document's passages may have changed; equal to the `indexed_at`
        of `passages`."""
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            return await SqlChunkingRepository(session).indexed_at(tenant_id)

    async def passages(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> DocumentPassages | None:
        """None while nothing is indexed. Raises `ChunksUnavailable` when Qdrant is down."""
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            state = await SqlChunkingRepository(session).state(tenant_id, document_id)
        if state is None or state.indexed_version_id is None:
            return None
        try:
            found = await self._store.payloads(tenant_id, document_id, state.indexed_version_id)
        except VectorStoreUnavailable:
            raise ChunksUnavailable from None
        if not found:
            return None
        passages: dict[int, PassageText] = {}
        for p in found:
            index = p.chunk_index if p.parent_index is None else p.parent_index
            passages.setdefault(
                index,
                PassageText(
                    index=index,
                    text=p.parent_text or p.text,
                    section=p.section,
                    page_start=p.page_start,
                    page_end=p.page_end,
                ),
            )
        first = found[0]
        return DocumentPassages(
            version_id=first.version_id,
            version=first.version,
            title=first.title,
            filename=first.filename,
            indexed_at=state.updated_at,
            passages=list(passages.values()),
        )


async def department_chunks(
    store: QdrantStore, tenant_id: uuid.UUID, department_id: uuid.UUID, limit: int = 256
) -> list[ChunkPayload]:
    """Spec 017 (FR-EVL-16): indexed chunks of one department, for synthetic drafts. The
    caller checked the reader may manage that department."""
    return await store.department_payloads(tenant_id, department_id, limit)


def open_store(settings: Settings) -> QdrantStore:
    """The chunk collection store for API wiring. No I/O until first use: the client's
    server-version probe is off (Qdrant is pinned, D-0068) so the API starts with Qdrant down."""
    client = AsyncQdrantClient(url=settings.qdrant_url, timeout=30, check_compatibility=False)
    return QdrantStore(settings, client=client)


class QdrantIndexSearch:
    """`retrieval.service.IndexSearch` over the chunk collection (FR-RET-03, D-0079): chunking
    owns the collection and its payload, so retrieval never queries Qdrant itself."""

    def __init__(self, store: QdrantStore) -> None:
        self._store = store

    async def hybrid(
        self,
        tenant_id: uuid.UUID,
        department: ScopeEntry,
        dense: list[float] | None,
        sparse: SparseVector | None,
        filters: SearchFilters,
        prefetch: int,
        limit: int,
    ) -> list[IndexHit]:
        try:
            points = await self._store.hybrid(
                tenant_id,
                department.department_id,
                [c.value for c in department.classifications],
                dense,
                sparse,
                filters.document_ids,
                filters.source,
                prefetch,
                limit,
            )
        except VectorStoreUnavailable:
            raise SearchUnavailable from None
        hits = []
        for p in points:
            try:
                payload = ChunkPayload.model_validate(p.payload)
            except ValidationError:
                # The error would carry chunk text (NFR-RET-04): skip, log the point id only.
                logger.warning("retrieval skipped malformed point id=%s", p.id)
                continue
            vectors = p.vector if isinstance(p.vector, dict) else {}
            vec = vectors.get("dense")
            hits.append(
                IndexHit(
                    chunk=IndexedChunk.model_validate(payload.model_dump(exclude={"tenant_id"})),
                    department_id=department.department_id,
                    score=p.score,
                    dense=[float(x) for x in vec]  # type: ignore[arg-type]
                    if isinstance(vec, list)
                    else None,
                )
            )
        return hits


class QdrantProvisioner:
    """`access.service.CollectionProvisioner` (FR-ACC-10, FR-ACC-16): chunking owns the
    department collections, so access never talks to Qdrant itself."""

    def __init__(self, store: QdrantStore) -> None:
        self._store = store

    async def ensure(self, department_id: uuid.UUID) -> None:
        await self._store.ensure_collection(department_id)

    async def drop(self, department_id: uuid.UUID) -> None:
        await self._store.drop_collection(department_id)


async def request_legacy_migration(queue: Queue) -> bool:
    """FR-ACC-17: queue the copy of the pre-department collection. One run at a time: False
    when one is already queued or running."""
    job = await queue.enqueue_job(MIGRATE_JOB, _job_id=MIGRATE_JOB, _queue_name=index_queue(queue))
    return job is not None
