"""Arq jobs of the chunking module: `index_document`, `unindex_document` (FR-CHK-01/02).
Resources (Qdrant, OpenAI, FastEmbed, tokenizer, ingestion reader) are created once in
`chunking_startup`; the DB engine is shared with ingestion (`ctx["db_engine"]`)."""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import tiktoken
from arq import Retry, cron
from arq.worker import func
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ai.embedding import OpenAIEmbedder
from app.core.ai.llm import LLM, OllamaLLM, build_fast_llm, build_llm
from app.core.ai.sparse import FastEmbedBm25
from app.core.config import Settings
from app.modules.chunking.indexer import (
    IndexDeps,
    RetryLater,
    chunker_version,
    index_document,
    retag_document,
    settle_after_failed_index,
    unindex_document,
)
from app.modules.chunking.repository import SqlChunkingRepository
from app.modules.chunking.service import (
    INDEX_JOB,
    MIGRATE_JOB,
    RETAG_JOB,
    UNINDEX_JOB,
    ArqIndexNotifier,
)
from app.modules.chunking.sweep import plan_sweep
from app.modules.chunking.vectorstore import QdrantStore, VectorStoreUnavailable
from app.modules.ingestion.service import IngestionReader

# D-0147: local LLM context on a whole document takes tens of minutes; the sweep's
# STUCK_AFTER must stay above this so a running job is not re-enqueued.
INDEX_TIMEOUT_S = 3600
# FR-CHK-08 retries plus re-reads when the active version moves during a run. Shared Arq
# budget: if versions change faster than it allows, Arq gives up with the state `indexing`
# and the sweep re-enqueues it after STUCK_AFTER (90 min, FR-CHK-11).
INDEX_MAX_TRIES = 10

log = logging.getLogger(__name__)


async def chunking_startup(ctx: dict[str, Any], settings: Settings) -> None:
    ctx["chunk_settings"] = settings
    ctx["chunk_store"] = QdrantStore(settings)
    ctx["embedder"] = OpenAIEmbedder(settings)
    ctx["sparse"] = FastEmbedBm25()
    ctx["tokenizer"] = tiktoken.get_encoding("cl100k_base")
    ctx["ingestion_reader"] = IngestionReader(ctx["db_engine"], settings)
    # FR-CK2-06: parsed text is already redacted (BR-CK2-02), so no RedactingLLM wrapper.
    ctx["context_llm"] = _context_llm(settings) if settings.chunk_context_enabled else None
    # FR-ACC-10: department collections are created by the access module when a department
    # is created (and retried by its sweep), not here.


def _context_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "local":
        return OllamaLLM(
            settings,
            model=settings.chunk_context_model or settings.llm_fast_model,
            num_ctx=settings.chunk_context_num_ctx,
            timeout_s=settings.chunk_context_timeout_s,
        )
    return build_fast_llm(settings) or build_llm(settings)


async def chunking_shutdown(ctx: dict[str, Any]) -> None:
    store = ctx.get("chunk_store")
    if store is not None:
        await store.close()
    llm = ctx.get("context_llm")
    if llm is not None:
        await llm.aclose()


def _deps(ctx: dict[str, Any], session: AsyncSession) -> IndexDeps:
    s: Settings = ctx["chunk_settings"]
    return IndexDeps(
        repo=SqlChunkingRepository(session),
        reader=ctx["ingestion_reader"],
        embedder=ctx["embedder"],
        sparse=ctx["sparse"],
        store=ctx["chunk_store"],
        tokenizer=ctx["tokenizer"],
        chunk_tokens=s.chunk_parent_tokens if s.chunk_parent_child_enabled else s.chunk_tokens,
        child_tokens=s.chunk_child_tokens if s.chunk_parent_child_enabled else None,
        chunk_overlap=s.chunk_overlap,
        chunk_min_section_tokens=s.chunk_min_section_tokens,
        max_retries=s.index_max_retries,
        embed_batch=s.embed_batch,
        llm=ctx.get("context_llm"),
        chunk_context_max_tokens=s.chunk_context_max_tokens,
        chunk_context_doc_tokens=s.chunk_context_doc_tokens,
        chunk_context_concurrency=s.chunk_context_concurrency,
        semantic_threshold=s.chunk_semantic_threshold if s.chunk_semantic_enabled else None,
    )


LOCK_BUSY_DEFER_S = 15


@asynccontextmanager
async def _document_lock(ctx: dict[str, Any], document_id: str) -> AsyncIterator[None]:
    """BR-ACC-01: index, unindex and re-tag of one document never run at the same time (two
    re-tags interleaved can delete every chunk; a re-tag beside an index run can leave chunks
    in a department the document left). A Postgres advisory lock held on its own connection
    for the whole job, released if the worker dies. Busy: the job is retried later."""
    async with ctx["db_engine"].connect() as conn:
        key = {"k": f"chunk-index:{document_id}"}
        got = await conn.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), key)
        await conn.commit()  # the lock belongs to the connection, not to a transaction
        if not got:
            raise Retry(defer=LOCK_BUSY_DEFER_S)
        try:
            yield
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), key)
            await conn.commit()


async def index_job(ctx: dict[str, Any], tenant_id: str, document_id: str) -> str:
    async with (
        _document_lock(ctx, document_id),
        AsyncSession(ctx["db_engine"], expire_on_commit=False) as session,
    ):
        deps, tenant, document = _deps(ctx, session), uuid.UUID(tenant_id), uuid.UUID(document_id)
        try:
            outcome = await index_document(deps, tenant, document)
        except RetryLater as retry:
            await settle_after_failed_index(deps, tenant, document)
            raise Retry(defer=retry.defer_s) from None
        if outcome == "failed":
            await settle_after_failed_index(deps, tenant, document)
        return outcome


async def unindex_job(ctx: dict[str, Any], tenant_id: str, document_id: str) -> str:
    async with (
        _document_lock(ctx, document_id),
        AsyncSession(ctx["db_engine"], expire_on_commit=False) as session,
    ):
        try:
            return await unindex_document(
                _deps(ctx, session), uuid.UUID(tenant_id), uuid.UUID(document_id)
            )
        except RetryLater as retry:
            raise Retry(defer=retry.defer_s) from None


async def retag_job(ctx: dict[str, Any], tenant_id: str, document_id: str) -> str:
    # Busy for all its tries means an index run holds the lock: that run reconciles with the
    # latest tags when it finishes or fails. Not covered: that run killed by its timeout or a
    # lost database connection (TD-0051).
    async with (
        _document_lock(ctx, document_id),
        AsyncSession(ctx["db_engine"], expire_on_commit=False) as session,
    ):
        try:
            return await retag_document(
                _deps(ctx, session), uuid.UUID(tenant_id), uuid.UUID(document_id)
            )
        except RetryLater as retry:
            raise Retry(defer=retry.defer_s) from None


async def migrate_legacy_job(ctx: dict[str, Any]) -> dict[str, int]:
    """FR-ACC-17: copy the pre-department collection to where each document is now (Unassigned
    for documents nobody has re-tagged since the upgrade), no re-embedding. Points of deleted
    documents are skipped. `copied + skipped == legacy` is the count check (AC-ACC-08)."""
    store: QdrantStore = ctx["chunk_store"]
    reader: IngestionReader = ctx["ingestion_reader"]

    async def route(
        tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> tuple[list[uuid.UUID], str] | None:
        access = await reader.get_document_access(tenant_id, document_id)
        return None if access is None else (access.department_ids, access.classification.value)

    try:
        copied, skipped = await store.migrate_legacy(route)
        return {"copied": copied, "skipped": skipped, "legacy": await store.legacy_count()}
    except VectorStoreUnavailable:
        raise Retry(defer=30) from None


# keep_result=0 so an Admin re-index right after a finished run is not deduplicated.
CHUNKING_FUNCTIONS = [
    func(
        index_job,
        name=INDEX_JOB,
        keep_result=0,
        timeout=INDEX_TIMEOUT_S,
        max_tries=INDEX_MAX_TRIES,
    ),
    func(unindex_job, name=UNINDEX_JOB, keep_result=0, timeout=120, max_tries=INDEX_MAX_TRIES),
    func(retag_job, name=RETAG_JOB, keep_result=0, timeout=INDEX_TIMEOUT_S, max_tries=20),
    # keep_result=0: a finished run must not block the next request (same id).
    func(migrate_legacy_job, name=MIGRATE_JOB, keep_result=0, timeout=3600, max_tries=3),
]


async def sweep_job(ctx: dict[str, Any]) -> dict[str, int]:
    settings: Settings = ctx["chunk_settings"]
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        plan = await plan_sweep(
            SqlChunkingRepository(session),
            ctx["ingestion_reader"],
            settings.default_tenant_id,
            chunker_version=chunker_version(settings.chunk_parent_child_enabled),
        )
    notifier = ArqIndexNotifier(lambda: _redis(ctx))
    for tenant, doc in plan.index:
        await notifier.document_activated(tenant, doc)
    for tenant, doc in plan.unindex:
        await notifier.document_deleted(tenant, doc)
    return {"index": len(plan.index), "unindex": len(plan.unindex)}


async def _redis(ctx: dict[str, Any]) -> Any:
    return ctx["redis"]


def chunking_cron(settings: Settings) -> list[Any]:
    minutes = settings.index_sweep_minutes
    # Offset 2 from the ingestion crons; one run at a time.
    return [cron(sweep_job, minute=set(range(2 % minutes, 60, minutes)), unique=True, timeout=120)]
