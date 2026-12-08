"""Arq jobs of the ingestion module: `ingest_version` and the sweep cron (plan "Pipeline").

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
from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.parsing import DoclingParser
from app.modules.ingestion.pipeline import PipelineDeps, RetryLater, process_version
from app.modules.ingestion.redaction import PresidioRedactor
from app.modules.ingestion.repository import PipelineRepository, SqlIngestionRepository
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

log = logging.getLogger(__name__)


def job_id(version_id: uuid.UUID) -> str:
    return f"ingest:{version_id}"


async def ingest_startup(ctx: dict[str, Any], settings: Settings) -> None:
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


# keep_result=0: no stored result, so the Admin retry (FR-ING-05) can re-enqueue the same
# job id right after a run finishes.
INGEST_FUNCTIONS = [
    func(
        ingest_version,
        name=INGEST_JOB,
        keep_result=0,
        timeout=INGEST_TIMEOUT_S,
        max_tries=INGEST_MAX_TRIES,
    )
]
INGEST_CRON = [cron(sweep, minute=set(range(0, 60, 5)), unique=True, timeout=120)]
