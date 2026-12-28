"""Index and unindex one document (FR-CHK-01..08). Free of Arq: `RetryLater` tells the job
wrapper to run again after a delay. Logs carry ids and counts only (NFR-CHK-04)."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core import tracing
from app.core.ai.embedding import Embedder, EmbeddingUnavailable
from app.core.ai.llm import LLM
from app.core.ai.sparse import SparseEncoder
from app.modules.chunking.children import split_children
from app.modules.chunking.chunker import Chunk, Tokenizer, chunk_document
from app.modules.chunking.contextualizer import contextualize, heading_context
from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.repository import ChunkingRepository
from app.modules.chunking.schemas import ChunkPayload, IndexStatus
from app.modules.chunking.semantic import semantic_breaks
from app.modules.chunking.vectorstore import Point, VectorStore, VectorStoreUnavailable
from app.modules.ingestion.schemas import ActiveParsed, DocumentAccess, ReadyVersionRef

PARSED_UNAVAILABLE = "parsed output unavailable"
# FR-ACC-09: chunks are written per department; a document without one is not searchable.
NO_DEPARTMENT = "document has no department"
# New version indexed, but deleting older versions' chunks failed: the state stays
# `indexed` with this marker and the sweep re-runs the cleanup (FR-CHK-06, BR-CHK-01).
CLEANUP_PENDING = "old chunks cleanup pending"
# FR-CHK-08: 10/20/40 s.
BACKOFF_BASE_S = 10.0
# FR-CK2-10: bump when chunk text or context changes; older rows are re-indexed by the sweep.
CHUNKER_VERSION = 2
# FR-TSQ-15: chunks made with parent-child on; switching the setting makes the others outdated.
PARENT_CHILD_VERSION = 3

# FR-CK2-11: rows of one sheet are alike, so an LLM blurb per chunk costs much and adds little.
SPREADSHEET_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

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
    async def get_document_access(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> DocumentAccess | None: ...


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
    chunk_min_section_tokens: int = 0  # FR-CHK-13
    llm: LLM | None = None  # FR-CK2-06; None means heading-path context only
    chunk_context_max_tokens: int = 100
    chunk_context_doc_tokens: int = 6000
    chunk_context_concurrency: int = 1
    semantic_threshold: float | None = None  # FR-CK2-09; None means structure only
    child_tokens: int | None = None  # FR-TSQ-13; None means chunks have no children
    embed_batch: int = 100  # NFR-CHK-03
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep

    @property
    def chunker_version(self) -> int:
        return chunker_version(self.child_tokens is not None)


def chunker_version(parent_child: bool) -> int:
    return PARENT_CHILD_VERSION if parent_child else CHUNKER_VERSION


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
    if (
        state.status == IndexStatus.INDEXED
        and state.indexed_version_id == active.version_id
        and state.chunker_version == deps.chunker_version
    ):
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
    if not parsed.department_ids:
        return await _fail(deps, tenant_id, document_id, NO_DEPARTMENT)

    try:
        # FR-TRC-03: own trace, same Langfuse session as the ingest run.
        with tracing.step(
            "index_document",
            session_id=str(document_id),
            input={"filename": parsed.filename, "version": parsed.version},
            metadata={"document_id": str(document_id), "version_id": str(parsed.version_id)},
        ) as root:
            points = await _points(deps, tenant_id, parsed)
            with tracing.step("qdrant.upsert") as span:
                span.record(
                    input=lambda: {
                        "departments": [str(d) for d in parsed.department_ids],
                        "points": [
                            {
                                "index": p.payload.chunk_index,
                                "context": p.payload.context,
                                "text": p.payload.text,
                            }
                            for p in points
                        ],
                    }
                )
                await deps.store.upsert(parsed.department_ids, points)
                span.update(output={"points": len(points)})
            root.update(output={"chunks": len(points)})
            # The tags were read before embedding, and an earlier failed run may have written
            # elsewhere. Reconcile with the tags as they are now, or the chunks stay searchable
            # where the document no longer is (BR-ACC-01).
            await _settle_tags(deps, tenant_id, document_id)
    except EmbeddingUnavailable as exc:
        # FR-CHK-17: the batch used up its own retries; a new run would redo every step.
        return await _fail(deps, tenant_id, document_id, str(exc))
    except VectorStoreUnavailable as exc:
        return await _retry_or_fail(deps, tenant_id, document_id, str(exc))

    return await _swap(deps, tenant_id, document_id, parsed, len(points))


async def _points(deps: IndexDeps, tenant_id: uuid.UUID, parsed: ActiveParsed) -> list[Point]:
    with tracing.step(
        "chunk",
        metadata={
            "chunk_tokens": deps.chunk_tokens,
            "chunk_overlap": deps.chunk_overlap,
            "chunk_min_section_tokens": deps.chunk_min_section_tokens,
        },
    ) as span:
        span.record(
            input=lambda: [
                {"kind": e.kind, "page": e.page, "section": e.section, "text": e.text}
                for e in parsed.parsed.elements
            ]
        )
        breaks = await _semantic_breaks(deps, parsed)
        chunks = chunk_document(
            parsed.parsed,
            deps.tokenizer,
            deps.chunk_tokens,
            deps.chunk_overlap,
            deps.chunk_min_section_tokens,
            breaks,
        )
        span.record(
            output=lambda: [
                {
                    "index": i,
                    "kind": c.kind,
                    "section": list(c.section),
                    "pages": [c.page_start, c.page_end],
                    "tokens": len(deps.tokenizer.encode(c.text)),
                    "text": c.text,
                }
                for i, c in enumerate(chunks)
            ],
        )
    contexts = await _contexts(deps, parsed, chunks)
    parents: list[tuple[int | None, str | None]] = [(None, None)] * len(chunks)
    if deps.child_tokens is not None:
        # One blurb per parent, shared by its children, so children add no LLM calls.
        pairs = split_children(chunks, deps.tokenizer, deps.child_tokens)
        parents = [(p, None if c.text == chunks[p].text else chunks[p].text) for p, c in pairs]
        contexts = [contexts[p] for p, _ in pairs]
        chunks = [c for _, c in pairs]
    # FR-CK2-07: vectors see context + text; the payload keeps `text` alone (BR-CK2-01).
    texts = [
        f"{ctx}\n\n{c.text}" if ctx else c.text for ctx, c in zip(contexts, chunks, strict=True)
    ]
    with tracing.step(
        "embed.dense",
        as_type="embedding",
        model=getattr(deps.embedder, "model", None),
        input=texts,
    ) as span:
        dense = await _embed(deps, parsed.document_id, texts)
        span.record(
            output=lambda: [
                {"index": i, "dim": len(v), "head": [round(x, 5) for x in v[:8]]}
                for i, v in enumerate(dense)
            ]
        )
    with tracing.step("embed.sparse", input=texts, metadata={"model": "Qdrant/bm25"}) as span:
        sparse = await deps.sparse.encode_documents(texts)
        span.record(
            output=lambda: [{"index": i, "nnz": len(v.indices)} for i, v in enumerate(sparse)]
        )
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
                context=contexts[i],
                parent_index=parents[i][0],
                parent_text=parents[i][1],
                section=list(c.section),
                page_start=c.page_start,
                page_end=c.page_end,
                kind=c.kind,
                source=parsed.source,
                title=parsed.title,
                filename=parsed.filename,
                classification=parsed.classification.value,
            ),
        )
        for i, c in enumerate(chunks)
    ]


async def _embed(
    deps: IndexDeps, document_id: uuid.UUID, texts: Sequence[str]
) -> list[list[float]]:
    """FR-CHK-17: a failed batch is sent again alone, so the contexts and the batches already
    embedded are kept. Each batch has the FR-CHK-08 retries."""
    out: list[list[float]] = []
    for start in range(0, len(texts), deps.embed_batch):
        batch = texts[start : start + deps.embed_batch]
        attempts = 0
        while True:
            try:
                out += await deps.embedder.embed(batch)
                break
            except EmbeddingUnavailable:
                attempts += 1
                if attempts > deps.max_retries:
                    raise
                log.warning(
                    "embed_batch_retry",
                    extra={
                        "document_id": str(document_id),
                        "first_chunk": start,
                        "attempts": attempts,
                    },
                )
                await deps.sleep(backoff_s(attempts))
    return out


async def _semantic_breaks(deps: IndexDeps, parsed: ActiveParsed) -> frozenset[int]:
    if deps.semantic_threshold is None:
        return frozenset()
    elements = parsed.parsed.elements
    # Empty texts get a zero vector, which never makes a break.
    vectors = await _embed(deps, parsed.document_id, [e.text or " " for e in elements])
    return semantic_breaks(elements, vectors, deps.semantic_threshold)


async def _contexts(deps: IndexDeps, parsed: ActiveParsed, chunks: list[Chunk]) -> list[str]:
    title = parsed.title
    if deps.llm is None or parsed.mime_type == SPREADSHEET_MIME:
        return [heading_context(title, c) for c in chunks]
    with tracing.step("chunk.context", model=deps.llm.model) as span:
        span.record(input=lambda: {"title": title, "chunks": [c.text for c in chunks]})
        doc = "\n\n".join(e.text for e in parsed.parsed.elements)
        out = await contextualize(
            deps.llm,
            deps.tokenizer,
            title,
            doc,
            chunks,
            deps.chunk_context_max_tokens,
            deps.chunk_context_doc_tokens,
            deps.chunk_context_concurrency,
        )
        span.record(
            output=lambda: {
                "chunks": len(chunks),
                "fallbacks": out.fallbacks,
                "contexts": [
                    {"index": i, "context": c.context, "fallback": c.fallback}
                    for i, c in enumerate(out.contexts)
                ],
            }
        )
    return [c.context for c in out.contexts]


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
        state.chunker_version = deps.chunker_version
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


async def retag_document(deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
    """FR-ACC-15: after a department or classification change, make the stored chunks match:
    copy to new department collections, remove from dropped ones, update the payload. No
    re-embedding. A document not indexed yet needs nothing: indexing writes it correctly."""
    access = await deps.reader.get_document_access(tenant_id, document_id)
    if access is None:
        return "gone"
    if not access.department_ids:
        return "no_department"
    try:
        found = await _settle_tags(deps, tenant_id, document_id)
    except VectorStoreUnavailable:
        raise RetryLater(BACKOFF_BASE_S) from None
    log.info("document_retagged", extra={"document_id": str(document_id), "moved": found})
    return "retagged" if found else "not_indexed"


SETTLE_ROUNDS = 5


async def settle_after_failed_index(
    deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> None:
    """BR-ACC-01: an index run that did not finish still has to apply a department or
    classification change made while it ran (the re-tag job waited for this run's lock and
    may have given up), or the chunks already stored stay where the document no longer is.
    Best effort: a store outage here is logged, and the retried index run reconciles again."""
    try:
        await _settle_tags(deps, tenant_id, document_id)
    except (VectorStoreUnavailable, RetryLater):
        log.warning("settle_after_failed_index", extra={"document_id": str(document_id)})


async def _settle_tags(deps: IndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID) -> bool:
    """BR-ACC-01: chunks must end where the document is now. Reconcile the stored chunks with
    the document's departments and classification, then re-read: a change made meanwhile is
    applied too. Still changing after `SETTLE_ROUNDS`: the job is retried. False when the
    document has no stored chunks (or is gone: the unindex path removes them)."""
    applied: tuple[set[uuid.UUID], str] | None = None
    found = False
    for _ in range(SETTLE_ROUNDS):
        access = await deps.reader.get_document_access(tenant_id, document_id)
        if access is None or not access.department_ids:
            return found
        now = (set(access.department_ids), access.classification.value)
        if now == applied:
            return found
        found = await deps.store.sync_document(
            tenant_id, document_id, access.department_ids, access.classification.value
        )
        applied = now
    raise RetryLater(BACKOFF_BASE_S)
