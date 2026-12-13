"""Arq jobs of the chunking module: `index_document`, `unindex_document` (FR-CHK-01/02).
Resources (Qdrant, OpenAI, FastEmbed, tokenizer, ingestion reader) are created once in
`chunking_startup`; the DB engine is shared with ingestion (`ctx["db_engine"]`)."""

import logging
import uuid
from typing import Any

import tiktoken
from arq import Retry, cron
from arq.worker import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ai.embedding import OpenAIEmbedder
from app.core.ai.sparse import FastEmbedBm25
from app.core.config import Settings
from app.modules.chunking.indexer import (
    IndexDeps,
    RetryLater,
    index_document,
    unindex_document,
)
from app.modules.chunking.repository import SqlChunkingRepository
from app.modules.chunking.service import INDEX_JOB, UNINDEX_JOB, ArqIndexNotifier
from app.modules.chunking.sweep import plan_sweep
from app.modules.chunking.vectorstore import QdrantStore, VectorStoreUnavailable
from app.modules.ingestion.service import IngestionReader

INDEX_TIMEOUT_S = 600
# FR-CHK-08 retries plus re-reads when the active version moves during a run. Shared Arq
# budget: if versions change faster than it allows, Arq gives up with the state `indexing`
# and the sweep re-enqueues it after STUCK_AFTER (30 min, FR-CHK-11).
INDEX_MAX_TRIES = 10

log = logging.getLogger(__name__)


async def chunking_startup(ctx: dict[str, Any], settings: Settings) -> None:
    ctx["chunk_settings"] = settings
    ctx["chunk_store"] = store = QdrantStore(settings)
    ctx["embedder"] = OpenAIEmbedder(settings)
    ctx["sparse"] = FastEmbedBm25()
    ctx["tokenizer"] = tiktoken.get_encoding("cl100k_base")
    ctx["ingestion_reader"] = IngestionReader(ctx["db_engine"], settings)
    ctx["collection_ready"] = False
    try:
        await store.ensure_collection()
        ctx["collection_ready"] = True
    except VectorStoreUnavailable:
        log.warning("qdrant_unavailable_at_startup")


async def chunking_shutdown(ctx: dict[str, Any]) -> None:
    store = ctx.get("chunk_store")
    if store is not None:
        await store.close()


def _deps(ctx: dict[str, Any], session: AsyncSession) -> IndexDeps:
    s: Settings = ctx["chunk_settings"]
    return IndexDeps(
        repo=SqlChunkingRepository(session),
        reader=ctx["ingestion_reader"],
        embedder=ctx["embedder"],
        sparse=ctx["sparse"],
        store=ctx["chunk_store"],
        tokenizer=ctx["tokenizer"],
        chunk_tokens=s.chunk_tokens,
        chunk_overlap=s.chunk_overlap,
        chunk_min_section_tokens=s.chunk_min_section_tokens,
        max_retries=s.index_max_retries,
    )


async def _ready(ctx: dict[str, Any]) -> None:
    if not ctx["collection_ready"]:
        try:
            await ctx["chunk_store"].ensure_collection()
        except VectorStoreUnavailable:
            # Qdrant down before any work: state untouched, retry later (spec "Error handling").
            raise Retry(defer=30) from None
        ctx["collection_ready"] = True


async def index_job(ctx: dict[str, Any], tenant_id: str, document_id: str) -> str:
    await _ready(ctx)
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        try:
            return await index_document(
                _deps(ctx, session), uuid.UUID(tenant_id), uuid.UUID(document_id)
            )
        except RetryLater as retry:
            raise Retry(defer=retry.defer_s) from None


async def unindex_job(ctx: dict[str, Any], tenant_id: str, document_id: str) -> str:
    await _ready(ctx)
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        try:
            return await unindex_document(
                _deps(ctx, session), uuid.UUID(tenant_id), uuid.UUID(document_id)
            )
        except RetryLater as retry:
            raise Retry(defer=retry.defer_s) from None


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
]


async def sweep_job(ctx: dict[str, Any]) -> dict[str, int]:
    settings: Settings = ctx["chunk_settings"]
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        plan = await plan_sweep(
            SqlChunkingRepository(session), ctx["ingestion_reader"], settings.default_tenant_id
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
