"""Arq jobs of the graphrag module (FR-GRF-02, FR-GRF-03, FR-GRF-08)."""

import uuid
from typing import Any

from arq import Retry, cron
from arq.worker import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ai.llm import AnyLLM, OllamaLLM, build_fast_llm, build_llm
from app.core.config import Settings
from app.core.jobs import RetryLater, document_lock, retryable
from app.modules.graphrag.indexer import GraphDeps, index_graph
from app.modules.graphrag.repository import SqlGraphRepository
from app.modules.graphrag.service import (
    GRAPH_BACKFILL_JOB,
    GRAPH_DEPARTMENT_JOB,
    GRAPH_JOB,
    queue_backfill,
    queue_department,
)
from app.modules.graphrag.store import GraphUnavailable, Neo4jGraphStore
from app.modules.graphrag.sweep import plan_graph_sweep


def extract_llm(settings: Settings) -> AnyLLM:
    """The wiring puts redaction in front of a cloud provider: chunk text is redacted at
    ingestion, a document title is not (BR-GRF-03, BR-AGT-06)."""
    if settings.llm_provider == "local":
        return OllamaLLM(
            settings, model=settings.graph_extract_model, timeout_s=settings.graph_extract_timeout_s
        )
    return build_fast_llm(settings) or build_llm(settings)


async def _index(ctx: dict[str, Any], tenant: uuid.UUID, document: uuid.UUID, llm: bool) -> str:
    settings: Settings = ctx["graph_settings"]
    async with (
        document_lock(ctx["db_engine"], "graph-index", str(document)),
        AsyncSession(ctx["db_engine"], expire_on_commit=False) as session,
    ):
        deps = GraphDeps(
            repo=SqlGraphRepository(session),
            documents=ctx["ingestion_reader"],
            chunks=ctx["chunk_reader"],
            store=ctx["graph_store"],
            llm=ctx["graph_llm"],
            batch_chunks=settings.graph_batch_chunks,
            max_chunks=settings.graph_max_chunks,
        )
        return await index_graph(deps, tenant, document, extract=llm)


async def graph_job(ctx: dict[str, Any], tenant_id: str, document_id: str) -> str:
    """After an event. Quick: deletions, re-tags and cached text need no LLM; new text is left
    to the backfill. A busy document is tried again, and the backfill sees its change anyway."""
    outcome = await _index(ctx, uuid.UUID(tenant_id), uuid.UUID(document_id), llm=False)
    if outcome == "more":
        await queue_backfill(ctx["redis"])
    return outcome


async def graph_backfill_job(ctx: dict[str, Any]) -> str:
    """FR-GRF-03: all LLM work, one batch of one document per run, then it queues itself behind
    whatever arrived meanwhile. The lock keeps it to one run at a time, so extraction never
    holds more than one worker slot."""
    try:
        async with document_lock(ctx["db_engine"], "graph-backfill", "all"):
            async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
                plan = await plan_graph_sweep(
                    SqlGraphRepository(session), ctx["ingestion_reader"], ctx["chunk_reader"]
                )
            if not plan.documents:
                return "done"
            outcome = await _index(ctx, *plan.documents[0], llm=True)
    except Retry:
        return "busy"  # another run goes on; or an event job has the document: the sweep resumes
    if outcome == "stuck":  # still first in the plan: going on would try it without a pause
        return outcome
    await queue_backfill(ctx["redis"])
    return outcome


@retryable
async def graph_department_job(ctx: dict[str, Any], tenant_id: str, department_id: str) -> str:
    """After a switch: on starts the backfill, off removes the department's nodes."""
    tenant, dept = uuid.UUID(tenant_id), uuid.UUID(department_id)
    store: Neo4jGraphStore = ctx["graph_store"]
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        repo = SqlGraphRepository(session)
        if dept in await repo.enabled(tenant):
            await queue_backfill(ctx["redis"])
            return "queued"
        # Before the nodes go: a run that stops halfway must not leave documents as indexed.
        await repo.set_pending(tenant, dept)
        await repo.commit()
        try:
            await store.delete_department(tenant, dept)
            await repo.set_cleared(tenant, dept)
            await repo.commit()
            # Again: a document written between the two steps has lost its state.
            await store.delete_department(tenant, dept)
            if dept in await repo.enabled(tenant):
                # Turned on meanwhile: what was written since is gone too.
                await repo.set_pending(tenant, dept)
                await repo.commit()
                await queue_backfill(ctx["redis"])
                return "queued"
        except GraphUnavailable:
            await repo.set_uncleared(tenant, dept)
            await repo.commit()
            raise RetryLater(60) from None
        return "cleared"


async def graph_sweep_job(ctx: dict[str, Any]) -> dict[str, int]:
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        plan = await plan_graph_sweep(
            SqlGraphRepository(session), ctx["ingestion_reader"], ctx["chunk_reader"]
        )
    for tenant, dept in plan.departments:
        await queue_department(ctx["redis"], tenant, dept)
    if plan.documents:
        await queue_backfill(ctx["redis"])
    return {"documents": len(plan.documents), "departments": len(plan.departments)}


GRAPH_FUNCTIONS = [
    func(graph_job, name=GRAPH_JOB, keep_result=0, timeout=300, max_tries=20),
    # One batch: GRAPH_BATCH_CHUNKS calls of at most GRAPH_EXTRACT_TIMEOUT_S.
    func(graph_backfill_job, name=GRAPH_BACKFILL_JOB, keep_result=0, timeout=3000, max_tries=1),
    func(graph_department_job, name=GRAPH_DEPARTMENT_JOB, keep_result=0, timeout=600, max_tries=20),
]


def graph_cron(settings: Settings) -> list[Any]:
    minutes = settings.index_sweep_minutes
    return [
        cron(graph_sweep_job, minute=set(range(4 % minutes, 60, minutes)), unique=True, timeout=120)
    ]
