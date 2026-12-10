"""Index and unindex one document (FR-CHK-01..08). Free of Arq: `RetryLater` tells the job
wrapper to run again after a delay. Logs carry ids and counts only (NFR-CHK-04)."""

import logging
import uuid
from dataclasses import dataclass
from typing import Protocol

from app.modules.chunking.chunker import Tokenizer, chunk_document
from app.modules.chunking.embedding import Embedder, EmbeddingUnavailable
from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.repository import ChunkingRepository
from app.modules.chunking.schemas import ChunkPayload, IndexStatus
from app.modules.chunking.sparse import SparseEncoder
from app.modules.chunking.vectorstore import Point, VectorStore, VectorStoreUnavailable
from app.modules.ingestion.schemas import ActiveParsed, ReadyVersionRef

PARSED_UNAVAILABLE = "parsed output unavailable"
# New version indexed, but deleting older versions' chunks failed: the state stays
# `indexed` with this marker and the sweep re-runs the cleanup (FR-CHK-06, BR-CHK-01).
CLEANUP_PENDING = "old chunks cleanup pending"
# FR-CHK-08: 10/20/40 s.
BACKOFF_BASE_S = 10.0

log = logging.getLogger(__name__)


class RetryLater(Exception):  # noqa: N818  # a signal, not an error
    def __init__(self, defer_s: float) -> None:
        super().__init__(f"retry in {defer_s}s")
        self.defer_s = defer_s


class ParsedReader(Protocol):
    """The part of `ingestion.service.IngestionReader` the indexer uses."""

    async def get_active_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ReadyVersionRef | None: ...
    async def get_active_parsed(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ActiveParsed | None: ...


@dataclass
class IndexDeps:
    repo: ChunkingRepository
    reader: ParsedReader
    embedder: Embedder
    sparse: SparseEncoder
    store: VectorStore
    tokenizer: Tokenizer
    chunk_tokens: int
    chunk_overlap: int
    max_retries: int


def backoff_s(attempts: int) -> float:
    return BACKOFF_BASE_S * float(2 ** max(attempts - 1, 0))


async def _state(deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID) -> ChunkIndexState:
    state = await deps.repo.state_for_update(tenant_id, document_id)
    if state is None:
        state = ChunkIndexState(
            document_id=document_id,
            tenant_id=tenant_id,
            status=IndexStatus.PENDING,
            chunk_count=0,
            attempts=0,
        )
        await deps.repo.add(state)
    return state


async def unindex_document(deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
    """FR-CHK-02 / BR-CHK-02: remove every chunk of a deleted document, then its state."""
    if await deps.reader.get_active_version(tenant_id, document_id) is not None:
        return "live"  # not deleted (stale event); nothing to do
    try:
        await deps.store.delete_document(tenant_id, document_id)
    except VectorStoreUnavailable:
        raise RetryLater(BACKOFF_BASE_S) from None
    await deps.repo.remove(tenant_id, document_id)
    await deps.repo.commit()
    log.info("document_unindexed", extra={"document_id": str(document_id)})
    return "removed"


async def index_document(deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
    active = await deps.reader.get_active_version(tenant_id, document_id)
    if active is None:
        # Deleted, or no active version (BR-CHK-01): nothing may stay searchable.
        return await unindex_document(deps, tenant_id, document_id)

    state = await _state(deps, tenant_id, document_id)
    if state.status == IndexStatus.INDEXED and state.indexed_version_id == active.version_id:
        if state.error != CLEANUP_PENDING:
            await deps.repo.commit()
            return "current"
        await deps.repo.commit()
        return await _cleanup(deps, tenant_id, document_id, active.version_id)
    if state.target_version_id != active.version_id or state.status == IndexStatus.FAILED:
        state.attempts = 0  # new target or a new trigger after `failed`: fresh retry budget
    state.status = IndexStatus.INDEXING
    state.target_version_id = active.version_id
    state.error = None
    await deps.repo.commit()

    parsed = await deps.reader.get_active_parsed(tenant_id, document_id)
    if parsed is None or parsed.version_id != active.version_id:
        if await deps.reader.get_active_version(tenant_id, document_id) != active:
            raise RetryLater(0)  # changed underneath us: re-read
        return await _fail(deps, tenant_id, document_id, PARSED_UNAVAILABLE)

    try:
        points = await _points(deps, tenant_id, parsed)
        await deps.store.upsert(points)
    except (EmbeddingUnavailable, VectorStoreUnavailable) as exc:
        return await _retry_or_fail(deps, tenant_id, document_id, str(exc))

    return await _swap(deps, tenant_id, document_id, parsed, len(points))


async def _points(deps: IndexDeps, tenant_id: uuid.UUID, parsed: ActiveParsed) -> list[Point]:
    chunks = chunk_document(parsed.parsed, deps.tokenizer, deps.chunk_tokens, deps.chunk_overlap)
    texts = [c.text for c in chunks]
    dense = await deps.embedder.embed(texts)
    sparse = await deps.sparse.encode_documents(texts)
    return [
        Point(
            dense=dense[i],
            sparse=sparse[i],
            payload=ChunkPayload(
                tenant_id=tenant_id,
                document_id=parsed.document_id,
                version_id=parsed.version_id,
                version=parsed.version,
                chunk_index=i,
                text=c.text,
                section=list(c.section),
                page_start=c.page_start,
                page_end=c.page_end,
                kind=c.kind,
                source=parsed.source,
                title=parsed.title,
                filename=parsed.filename,
            ),
        )
        for i, c in enumerate(chunks)
    ]


async def _swap(
    deps: IndexDeps,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    parsed: ActiveParsed,
    chunk_count: int,
) -> str:
    """FR-CHK-06: new chunks are written; now drop older versions, unless the document moved
    on meanwhile (stale) or was deleted."""
    now = await deps.reader.get_active_version(tenant_id, document_id)
    if now is not None and now.version_id == parsed.version_id:
        # The new version is complete: record it first, so a cleanup failure never turns
        # into `failed` with two versions left searchable.
        state = await _state(deps, tenant_id, document_id)
        state.status = IndexStatus.INDEXED
        state.indexed_version_id = parsed.version_id
        state.indexed_version = parsed.version
        state.target_version_id = parsed.version_id
        state.chunk_count = chunk_count
        state.error = CLEANUP_PENDING
        state.attempts = 0
        await deps.repo.commit()
        log.info(
            "document_indexed",
            extra={"document_id": str(document_id), "chunk_count": chunk_count},
        )
        return await _cleanup(deps, tenant_id, document_id, parsed.version_id)
    try:
        if now is None:
            await deps.store.delete_document(tenant_id, document_id)
        else:
            await deps.store.delete_version(tenant_id, document_id, parsed.version_id)
    except VectorStoreUnavailable:
        # Next run re-reads the active version; its swap removes these points too.
        raise RetryLater(BACKOFF_BASE_S) from None
    if now is None:
        await deps.repo.remove(tenant_id, document_id)
        await deps.repo.commit()
        return "removed"
    # Active version moved on: this version's points are gone; index the new one.
    log.info("index_stale_version", extra={"document_id": str(document_id)})
    raise RetryLater(0)


async def _cleanup(
    deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID, keep_version_id: uuid.UUID
) -> str:
    try:
        await deps.store.delete_other_versions(tenant_id, document_id, keep_version_id)
    except VectorStoreUnavailable:
        log.warning("index_cleanup_retry", extra={"document_id": str(document_id)})
        raise RetryLater(BACKOFF_BASE_S) from None
    state = await _state(deps, tenant_id, document_id)
    if state.indexed_version_id == keep_version_id and state.error == CLEANUP_PENDING:
        state.error = None
    await deps.repo.commit()
    return "indexed"


async def _retry_or_fail(
    deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID, message: str
) -> str:
    state = await _state(deps, tenant_id, document_id)
    state.attempts += 1
    if state.attempts > deps.max_retries:
        await deps.repo.commit()
        return await _fail(deps, tenant_id, document_id, message)
    attempts = state.attempts
    state.status = IndexStatus.PENDING
    await deps.repo.commit()
    log.warning("index_retry", extra={"document_id": str(document_id), "attempts": attempts})
    raise RetryLater(backoff_s(attempts))


async def _fail(deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID, message: str) -> str:
    """FR-CHK-08: `failed` with a safe message; the previous version's chunks stay."""
    state = await _state(deps, tenant_id, document_id)
    state.status = IndexStatus.FAILED
    state.error = message
    await deps.repo.commit()
    log.warning("index_failed", extra={"document_id": str(document_id), "error": message})
    return "failed"
