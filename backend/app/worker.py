"""Arq worker entrypoint: `arq app.worker.WorkerSettings`. Importing loads settings."""

from typing import Any, ClassVar

from app.core.config import load_settings
from app.core.jobs import ping
from app.core.logging import configure_logging
from app.core.queue import redis_settings
from app.core.telemetry import configure_telemetry, shutdown_telemetry
from app.core.tracing import configure_tracing, shutdown_tracing
from app.modules.access.jobs import access_cron
from app.modules.chunking.jobs import (
    CHUNKING_FUNCTIONS,
    chunking_cron,
    chunking_shutdown,
    chunking_startup,
)
from app.modules.chunking.service import ArqIndexNotifier, QdrantProvisioner
from app.modules.ingestion.jobs import (
    INGEST_CRON,
    INGEST_FUNCTIONS,
    ingest_shutdown,
    ingest_startup,
)

_settings = load_settings()  # fails fast, naming missing keys (FR-FND-03)


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(_settings.log_level)
    configure_telemetry(_settings, service_name="enterprise-rag-worker")
    configure_tracing(_settings)  # after telemetry: Langfuse reuses its provider
    await ingest_startup(ctx, _settings)
    await chunking_startup(ctx, _settings)  # reuses ctx["db_engine"] from ingestion
    ctx["index_notifier"] = ArqIndexNotifier(lambda: _redis(ctx))  # FR-CHK-01, read by ingestion
    # FR-ACC-10: the provisioning sweep creates department collections through chunking.
    ctx["access_settings"] = _settings
    ctx["collection_provisioner"] = QdrantProvisioner(ctx["chunk_store"])


async def _redis(ctx: dict[str, Any]) -> Any:
    return ctx["redis"]


async def shutdown(ctx: dict[str, Any]) -> None:
    await chunking_shutdown(ctx)
    await ingest_shutdown(ctx)
    shutdown_tracing()
    shutdown_telemetry()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping, *INGEST_FUNCTIONS, *CHUNKING_FUNCTIONS]
    cron_jobs: ClassVar[list[Any]] = [
        *INGEST_CRON,
        *chunking_cron(_settings),
        *access_cron(_settings),
    ]
    # D-0112 (supersedes D-0055): two jobs at once so a long parse does not block the queue;
    # worker memory sized for two Docling + Presidio jobs.
    max_jobs = 2
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings(_settings)
