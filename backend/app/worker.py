"""Arq worker entrypoint: `arq app.worker.WorkerSettings`. Importing loads settings."""

from typing import Any, ClassVar

from app.core.config import load_settings
from app.core.jobs import ping
from app.core.logging import configure_logging
from app.core.queue import redis_settings
from app.core.telemetry import configure_telemetry, shutdown_telemetry
from app.core.tracing import configure_tracing, shutdown_tracing

_settings = load_settings()  # fails fast, naming missing keys (FR-FND-03)


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(_settings.log_level)
    configure_telemetry(_settings, service_name="enterprise-rag-worker")
    configure_tracing(_settings)  # after telemetry: Langfuse reuses its provider


async def shutdown(ctx: dict[str, Any]) -> None:
    shutdown_tracing()
    shutdown_telemetry()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings(_settings)
