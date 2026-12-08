"""Arq worker entrypoint: `arq app.worker.WorkerSettings`. Importing loads settings."""

from typing import Any, ClassVar

from app.core.config import load_settings
from app.core.jobs import ping
from app.core.logging import configure_logging
from app.core.queue import redis_settings
from app.core.telemetry import configure_telemetry, shutdown_telemetry
from app.core.tracing import configure_tracing, shutdown_tracing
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


async def shutdown(ctx: dict[str, Any]) -> None:
    await ingest_shutdown(ctx)
    shutdown_tracing()
    shutdown_telemetry()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping, *INGEST_FUNCTIONS]
    cron_jobs: ClassVar[list[Any]] = INGEST_CRON
    # D-0055: one job at a time so two documents never hold Docling + Presidio memory at once.
    max_jobs = 1
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings(_settings)
