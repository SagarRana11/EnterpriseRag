"""Arq jobs of the ingestion module: `ingest_version`, the sweep cron (plan "Pipeline"), and
Drive sync with its poll cron (FR-ING-14, D-0056).

Worker resources (DB engine, object store, scanner, parser) are created once in `startup`.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from arq import cron
from arq.worker import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.ai.llm import build_llm
from app.core.ai.vision import OllamaVisionDescriber
from app.core.config import Settings
from app.core.db import create_engine
from app.core.guardrails.injection import INJECTION_MODEL
from app.core.guardrails.names import OnnxNameFinder
from app.core.guardrails.onnx_text import OnnxTextClassifier
from app.core.guardrails.pii import PresidioTextRedactor
from app.core.guardrails.risk import ContextualRiskAssessor
from app.core.jobs import retryable
from app.modules.guardrails.service import DocumentRiskEvents
from app.modules.ingestion.connectors import (
    IMPORT_JOB,
    SYNC_JOB,
    SyncDeps,
    import_files,
    sync_job_id,
    sync_tenant,
)
from app.modules.ingestion.gdrive import TokenCipher, google_drive_factory
from app.modules.ingestion.imports import RedisImportLog
from app.modules.ingestion.models import VersionStatus
from app.modules.ingestion.notify import NULL_NOTIFIER
from app.modules.ingestion.parsing import DoclingParser
from app.modules.ingestion.pipeline import PipelineDeps, describe_figures, process_version
from app.modules.ingestion.redaction import PresidioRedactor
from app.modules.ingestion.repository import (
    GdriveRepository,
    PipelineRepository,
    SqlIngestionRepository,
)
from app.modules.ingestion.review import Parse
from app.modules.ingestion.scanners import ClamdScanner, RiskInjectionDetector
from app.modules.ingestion.schemas import DocumentAccess, ParsedDocument
from app.modules.ingestion.service import ENCRYPT_JOB, INGEST_JOB
from app.modules.ingestion.storage import EncryptingObjectStore, ObjectStore, open_object_store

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
ENCRYPT_TIMEOUT_S = 6 * 3600

log = logging.getLogger(__name__)


def job_id(version_id: uuid.UUID) -> str:
    return f"ingest:{version_id}"


async def ingest_startup(ctx: dict[str, Any], settings: Settings) -> None:
    ctx["settings"] = settings
    ctx["db_engine"] = create_engine(settings)
    ctx["object_store"] = open_object_store(settings)
    ctx["scanner"] = ClamdScanner.from_settings(settings)
    ctx["parser"] = DoclingParser(
        figures=settings.vision_enabled,
        min_area=settings.vision_min_area,
        context_words=settings.vision_context_words,
        min_width=settings.vision_min_width,
    )
    ctx["describer"] = OllamaVisionDescriber(settings) if settings.vision_enabled else None
    model = OnnxTextClassifier(INJECTION_MODEL, subfolder="onnx")
    await asyncio.to_thread(model.warm_up)  # model loads once per worker (NFR-GRD-04)
    # D-0210: one name model per worker, shared with the graph and evaluation wiring.
    ctx["name_finder"] = names = OnnxNameFinder()
    text_redactor = PresidioTextRedactor(
        allow_terms=settings.pii_allow_terms.split(","), names=names
    )
    ctx["risk_llm"] = llm = build_llm(settings)
    # Spec 015 (D-0142): rules and ProtectAI find candidates, the LLM judges the uncertain
    # band; a remote LLM gets PII-redacted excerpts only (BR-INJ-01).
    ctx["injection"] = RiskInjectionDetector(
        ContextualRiskAssessor(
            model,
            llm,
            low=settings.guardrail_risk_low,
            high=settings.guardrail_risk_high,
            context_tokens=settings.guardrail_risk_context_tokens,
            max_judged=settings.guardrail_risk_max_judged,
            judge_timeout_s=settings.guardrail_risk_judge_timeout_s,
            redactor=text_redactor if settings.llm_provider != "local" else None,
            reason_redactor=text_redactor,
        )
    )
    ctx["risk_events"] = DocumentRiskEvents(
        async_sessionmaker(ctx["db_engine"], expire_on_commit=False), text_redactor
    )
    ctx["redactor"] = redactor = PresidioRedactor(text_redactor)
    await redactor.warm_up()


async def ingest_shutdown(ctx: dict[str, Any]) -> None:
    engine = ctx.get("db_engine")
    if engine is not None:
        await engine.dispose()
    describer = ctx.get("describer")
    if describer is not None:
        await describer.aclose()
    llm = ctx.get("risk_llm")
    if llm is not None:
        await llm.aclose()


def _deps(ctx: dict[str, Any], repo: PipelineRepository) -> PipelineDeps:
    return PipelineDeps(
        repo=repo,
        store=ctx["object_store"],
        scanner=ctx["scanner"],
        parser=ctx["parser"],
        injection=ctx["injection"],
        redactor=ctx["redactor"],
        describer=ctx.get("describer"),
        max_pictures=ctx["settings"].vision_max_pictures,
        vision_concurrency=ctx["settings"].vision_concurrency,
        # Set by worker.py (chunking implementation, FR-CHK-01).
        notifier=ctx.get("index_notifier", NULL_NOTIFIER),
        risk_events=ctx.get("risk_events"),
        gate=ctx.get("privacy"),  # set by worker.py (spec 023)
    )


def parse_original(ctx: dict[str, Any]) -> Parse:
    """FR-PII-27: the text of a stored file again, without the scans it already passed."""

    async def parse(data: bytes, filename: str, ids: dict[str, str]) -> ParsedDocument:
        async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
            deps = _deps(ctx, SqlIngestionRepository(session))
            parsed = await deps.parser.parse(data, filename)
            described, _, _ = await describe_figures(deps, parsed, ids)
        return described

    return parse


@retryable
async def ingest_version(ctx: dict[str, Any], version_id: str) -> str:
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        repo = SqlIngestionRepository(session)
        status = await process_version(_deps(ctx, repo), uuid.UUID(version_id))
    return status.value if status else "missing"


@dataclass(frozen=True)
class SweepPlan:
    requeue: list[uuid.UUID]
    # (version id, original object key) of recently malware-rejected versions.
    purge: list[tuple[uuid.UUID, str]]


async def plan_sweep(repo: PipelineRepository, now: datetime) -> SweepPlan:
    """Read-only: stale pending/processing versions to re-enqueue, rejected originals to
    re-delete. Ends the transaction before the caller does network calls."""
    stale = await repo.stale_versions(VersionStatus.PENDING, now - STALE_PENDING, SWEEP_BATCH)
    stale += await repo.stale_versions(
        VersionStatus.PROCESSING, now - STALE_PROCESSING, SWEEP_BATCH
    )
    rejected = await repo.rejected_since(now - REJECTED_WINDOW, SWEEP_BATCH)
    # Copy before rollback: rollback expires ORM rows (L-0014).
    plan = SweepPlan(requeue=[v.id for v in stale], purge=[(v.id, v.object_key) for v in rejected])
    await repo.rollback()
    return plan


async def run_sweep(plan: SweepPlan, redis: Any, store: ObjectStore) -> dict[str, int]:
    for vid in plan.requeue:
        await redis.enqueue_job(INGEST_JOB, str(vid), _job_id=job_id(vid))
    deleted = 0
    for vid, key in plan.purge:
        try:
            # Existence check first: a cheap HEAD instead of a delete every 5 minutes.
            if await store.exists(key):
                await store.delete(key)
                deleted += 1
        except Exception:
            log.warning("sweep_delete_failed", extra={"version_id": str(vid)})
    return {"requeued": len(plan.requeue), "rejected_deleted": deleted}


async def sweep(ctx: dict[str, Any]) -> dict[str, int]:
    """Cron: re-enqueue stale pending/processing versions; re-delete rejected originals."""
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        plan = await plan_sweep(SqlIngestionRepository(session), datetime.now(UTC))
    return await run_sweep(plan, ctx["redis"], ctx["object_store"])


async def encrypt_stored_originals(
    repo: PipelineRepository, store: EncryptingObjectStore
) -> dict[str, int]:
    """FR-PII-30: files stored before encryption. Safe to stop and repeat: a file is replaced in
    one step, and encrypted ones are skipped. The row lock keeps a version from being rejected,
    and its file deleted, between reading and writing it."""
    done = {"encrypted": 0, "skipped": 0, "failed": 0}
    after: uuid.UUID | None = None
    while ids := await repo.version_ids_after(after, SWEEP_BATCH):
        await repo.rollback()
        for version_id in ids:
            version = await repo.version_by_id_for_update(version_id)
            key = version.object_key if version is not None else None
            infected = (
                version is not None
                and version.status == VersionStatus.REJECTED
                and version.quarantine_reason is None
                and not version.needs_review
            )
            try:
                changed = key is not None and not infected and await store.encrypt_stored(key)
                done["encrypted" if changed else "skipped"] += 1
            except Exception as exc:  # noqa: BLE001  # the other files go on; run it again
                done["failed"] += 1
                log.warning(
                    "original_not_encrypted",
                    extra={"version_id": str(version_id), "error": type(exc).__name__},
                )
            await repo.rollback()
        after = ids[-1]
    return done


async def encrypt_originals(ctx: dict[str, Any]) -> dict[str, int] | str:
    if ctx["settings"].pii_data_keys is None:
        return "disabled"
    async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
        return await encrypt_stored_originals(SqlIngestionRepository(session), ctx["object_store"])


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
    access: dict[str, Any],
    repo: GdriveRepository | None = None,
) -> dict[str, int] | str:
    """D-0060: import Drive files an Admin picked in the browser."""
    settings: Settings = ctx["settings"]
    if not settings.gdrive_enabled:
        return "disabled"
    if repo is None:
        async with AsyncSession(ctx["db_engine"], expire_on_commit=False) as session:
            return await gdrive_import(
                ctx, tenant_id, file_ids, access, SqlIngestionRepository(session)
            )
    deps = SyncDeps(
        repo=repo,
        store=ctx["object_store"],
        enqueuer=_RedisEnqueuer(ctx),
        cipher=ctx.get("gdrive_cipher") or TokenCipher.from_settings(settings),
        drive_factory=ctx.get("drive_factory") or google_drive_factory(settings),
        max_bytes=settings.ingest_max_bytes,
    )
    result = await import_files(
        deps,
        RedisImportLog(ctx["redis"]),
        uuid.UUID(tenant_id),
        file_ids,
        DocumentAccess.model_validate(access),
    )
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
    func(encrypt_originals, name=ENCRYPT_JOB, keep_result=0, timeout=ENCRYPT_TIMEOUT_S),
]
INGEST_CRON = [
    cron(sweep, minute=set(range(0, 60, 5)), unique=True, timeout=120),
    # Checked every 5 minutes; each tenant syncs once GDRIVE_POLL_MINUTES have passed.
    cron(gdrive_poll, minute=set(range(1, 60, 5)), unique=True, timeout=60),
]
