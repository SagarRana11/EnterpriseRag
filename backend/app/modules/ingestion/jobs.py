"""Arq jobs of the ingestion module: `ingest_version`, the sweep cron (plan "Pipeline"), and
Drive sync with its poll cron (FR-ING-14, D-0056).

Worker resources (DB engine, object store, scanner, parser) are created once in `startup`.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from arq import Retry, cron
from arq.worker import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import create_engine
from app.modules.ingestion.connectors import (
    IMPORT_JOB,
    SYNC_JOB,
    SyncDeps,
    import_files,
    sync_job_id,
    sync_tenant,
)
from app.modules.ingestion.gdrive import TokenCipher, google_drive_factory
from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.notify import NULL_NOTIFIER
from app.modules.ingestion.parsing import DoclingParser
from app.modules.ingestion.pipeline import PipelineDeps, RetryLater, process_version
from app.modules.ingestion.redaction import PresidioRedactor
from app.modules.ingestion.repository import (
    GdriveRepository,
    PipelineRepository,
    SqlIngestionRepository,
)
from app.modules.ingestion.scanners import ClamdScanner, HeuristicInjectionDetector
from app.modules.ingestion.service import INGEST_JOB
from app.modules.ingestion.storage import S3ObjectStore

# Docling on a large scanned PDF can take minutes; the Arq default (300 s) is too short.
INGEST_TIMEOUT_S = 900
# 4 parse attempts (FR-ING-12) plus room for scanner-unavailable retries. When tries run
# out the version stays pending/processing and the sweep re-enqueues it.
INGEST_MAX_TRIES = 8
# D-0045 / TD-0025: re-enqueue versions whose job was lost.
STALE_PENDING = timedelta(minutes=10)
# Longer than INGEST_TIMEOUT_S plus the largest backoff: a live job is never re-enqueued
# (and the per-version job id makes a duplicate enqueue a no-op anyway).
STALE_PROCESSING = timedelta(minutes=30)
# TD-0027: re-delete originals of recently malware-rejected versions (D-0050: an Admin
# rejection of a quarantined version keeps its original).
REJECTED_WINDOW = timedelta(days=1)
SWEEP_BATCH = 100
# Downloads only; parsing runs in the per-version ingest jobs it enqueues.
GDRIVE_SYNC_TIMEOUT_S = 1800

log = logging.getLogger(__name__)


def job_id(version_id: uuid.UUID) -> str:
    return f"ingest:{version_id}"


async def ingest_startup(ctx: dict[str, Any], settings: Settings) -> None:
    ctx["settings"] = settings
    ctx["db_engine"] = create_engine(settings)
    ctx["object_store"] = S3ObjectStore.from_settings(settings)
    ctx["scanner"] = ClamdScanner.from_settings(settings)
    ctx["parser"] = DoclingParser()
    ctx["injection"] = HeuristicInjectionDetector()
    ctx["redactor"] = redactor = PresidioRedactor()
    await redactor.warm_up()


async def ingest_shutdown(ctx: dict[str, Any]) -> None:
    engine = ctx.get("db_engine")
    if engine is not None:
        await engine.dispose()


def _deps(ctx: dict[str, Any], repo: PipelineRepository) -> PipelineDeps:
    return PipelineDeps(
        repo=repo,
        store=ctx["object_store"],
        scanner=ctx["scanner"],
        parser=ctx["parser"],
        injection=ctx["injection"],
        redactor=ctx["redactor"],
        # Set by worker.py (chunking implementation, FR-CHK-01).
        notifier=ctx.get("index_notifier", NULL_NOTIFIER),
    )


async def ingest_version(ctx: dict[str, Any], version_id: str) -> str:
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        repo = SqlIngestionRepository(session)
        try:
            status = await process_version(_deps(ctx, repo), uuid.UUID(version_id))
        except RetryLater as retry:
            raise Retry(defer=retry.defer_s) from None
    return status.value if status else "missing"


async def sweep(ctx: dict[str, Any], repo: PipelineRepository | None = None) -> dict[str, int]:
    """Re-enqueue stale pending/processing versions; re-delete rejected originals."""
    if repo is None:
        async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
            return await sweep(ctx, SqlIngestionRepository(session))
    now = datetime.now(UTC)
    stale = await repo.stale_versions(VersionStatus.PENDING, now - STALE_PENDING, SWEEP_BATCH)
    stale += await repo.stale_versions(
        VersionStatus.PROCESSING, now - STALE_PROCESSING, SWEEP_BATCH
    )
    rejected = await repo.rejected_since(now - REJECTED_WINDOW, SWEEP_BATCH)
    # Copy before rollback: rollback expires ORM rows (L-0014).
    stale_ids = [v.id for v in stale]
    rejected_keys = [(v.id, v.object_key) for v in rejected]
    await repo.rollback()  # read-only; end the transaction before network calls
    for vid in stale_ids:
        await ctx["redis"].enqueue_job(INGEST_JOB, str(vid), _job_id=job_id(vid))
    deleted = 0
    for vid, key in rejected_keys:
        try:
            # Existence check first: a cheap HEAD instead of a delete every 5 minutes.
            if await ctx["object_store"].exists(key):
                await ctx["object_store"].delete(key)
                deleted += 1
        except Exception:
            log.warning("sweep_delete_failed", extra={"version_id": str(vid)})
    return {"requeued": len(stale_ids), "rejected_deleted": deleted}


class _RedisEnqueuer:
    """Worker-side ingest enqueue for versions created by a Drive sync."""

    def __init__(self, ctx: dict[str, Any]) -> None:
        self._redis = ctx["redis"]

    async def enqueue_ingest(self, version_id: uuid.UUID) -> None:
        await self._redis.enqueue_job(INGEST_JOB, str(version_id), _job_id=job_id(version_id))


async def gdrive_sync(
    ctx: dict[str, Any], tenant_id: str, repo: GdriveRepository | None = None
) -> dict[str, int] | str:
    settings: Settings = ctx["settings"]
    if not settings.gdrive_enabled:
        return "disabled"
    if repo is None:
        async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
            return await gdrive_sync(ctx, tenant_id, SqlIngestionRepository(session))
    deps = SyncDeps(
        repo=repo,
        store=ctx["object_store"],
        enqueuer=_RedisEnqueuer(ctx),
        cipher=ctx.get("gdrive_cipher") or TokenCipher.from_settings(settings),
        drive_factory=ctx.get("drive_factory") or google_drive_factory(settings),
        max_bytes=settings.ingest_max_bytes,
    )
    result = await sync_tenant(deps, uuid.UUID(tenant_id))
    return result.model_dump() if result is not None else "not_connected"


async def gdrive_import(
    ctx: dict[str, Any],
    tenant_id: str,
    file_ids: list[str],
    repo: GdriveRepository | None = None,
) -> dict[str, int] | str:
    """D-0060: import Drive files an Admin picked in the browser."""
    settings: Settings = ctx["settings"]
    if not settings.gdrive_enabled:
        return "disabled"
    if repo is None:
        async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
            return await gdrive_import(ctx, tenant_id, file_ids, SqlIngestionRepository(session))
    deps = SyncDeps(
        repo=repo,
        store=ctx["object_store"],
        enqueuer=_RedisEnqueuer(ctx),
        cipher=ctx.get("gdrive_cipher") or TokenCipher.from_settings(settings),
        drive_factory=ctx.get("drive_factory") or google_drive_factory(settings),
        max_bytes=settings.ingest_max_bytes,
    )
    result = await import_files(deps, uuid.UUID(tenant_id), file_ids)
    return result.model_dump() if result is not None else "not_connected"


async def gdrive_poll(ctx: dict[str, Any], repo: GdriveRepository | None = None) -> int:
    """FR-ING-14: enqueue a sync for every tenant with a folder older than
    GDRIVE_POLL_MINUTES. Revoked connections are not polled (D-0056)."""
    settings: Settings = ctx["settings"]
    if not settings.gdrive_enabled:
        return 0
    if repo is None:
        async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
            return await gdrive_poll(ctx, SqlIngestionRepository(session))
    due_before = datetime.now(UTC) - timedelta(minutes=settings.gdrive_poll_minutes)
    tenants = await repo.tenants_due_for_sync(due_before)
    await repo.rollback()
    for tenant in tenants:
        await ctx["redis"].enqueue_job(SYNC_JOB, str(tenant), _job_id=sync_job_id(tenant))
    return len(tenants)


# keep_result=0: no stored result, so the Admin retry (FR-ING-05) can re-enqueue the same
# job id right after a run finishes.
INGEST_FUNCTIONS = [
    func(
        ingest_version,
        name=INGEST_JOB,
        keep_result=0,
        timeout=INGEST_TIMEOUT_S,
        max_tries=INGEST_MAX_TRIES,
    ),
    # keep_result=0 so a manual sync right after a finished one is not deduplicated.
    func(gdrive_sync, name=SYNC_JOB, keep_result=0, timeout=GDRIVE_SYNC_TIMEOUT_S, max_tries=1),
    func(gdrive_import, name=IMPORT_JOB, keep_result=0, timeout=GDRIVE_SYNC_TIMEOUT_S, max_tries=1),
]
INGEST_CRON = [
    cron(sweep, minute=set(range(0, 60, 5)), unique=True, timeout=120),
    # Checked every 5 minutes; each tenant syncs once GDRIVE_POLL_MINUTES have passed.
    cron(gdrive_poll, minute=set(range(1, 60, 5)), unique=True, timeout=60),
]
