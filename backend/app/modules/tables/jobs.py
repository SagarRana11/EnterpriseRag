"""Arq jobs of the tables module (FR-TSQ-01)."""

import uuid
from typing import Any

from arq import cron
from arq.worker import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.jobs import document_lock, index_queue, retryable
from app.modules.tables.indexer import TableIndexDeps, index_tables
from app.modules.tables.repository import SqlTablesRepository
from app.modules.tables.service import TABLES_JOB
from app.modules.tables.sweep import plan_tables_sweep


@retryable
async def tables_job(ctx: dict[str, Any], tenant_id: str, document_id: str) -> str:
    settings: Settings = ctx["tables_settings"]
    async with (
        document_lock(ctx["db_engine"], "tables-index", document_id),
        AsyncSession(ctx["db_engine"], expire_on_commit=False) as session,
    ):
        deps = TableIndexDeps(
            repo=SqlTablesRepository(session),
            reader=ctx["ingestion_reader"],
            max_rows=settings.table_max_stored_rows,
        )
        return await index_tables(deps, uuid.UUID(tenant_id), uuid.UUID(document_id))


async def tables_sweep_job(ctx: dict[str, Any]) -> int:
    settings: Settings = ctx["tables_settings"]
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        due = await plan_tables_sweep(
            SqlTablesRepository(session), ctx["ingestion_reader"], settings.default_tenant_id
        )
    for tenant, doc in due:
        # Fixed id: a document still waiting from the last sweep is not queued twice.
        await ctx["redis"].enqueue_job(
            TABLES_JOB,
            str(tenant),
            str(doc),
            _job_id=f"tables:{doc}:sweep",
            _queue_name=index_queue(ctx["redis"]),
        )
    return len(due)


TABLES_FUNCTIONS = [func(tables_job, name=TABLES_JOB, keep_result=0, timeout=300, max_tries=20)]


def tables_cron(settings: Settings) -> list[Any]:
    minutes = settings.index_sweep_minutes
    return [
        cron(
            tables_sweep_job, minute=set(range(3 % minutes, 60, minutes)), unique=True, timeout=120
        )
    ]
