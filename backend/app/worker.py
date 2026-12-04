"""Arq worker entrypoint: `arq app.worker.WorkerSettings`. Importing loads settings."""

from typing import Any, ClassVar

from app.core.config import load_settings
from app.core.jobs import ping
from app.core.logging import configure_logging
from app.core.queue import redis_settings

_settings = load_settings()  # fails fast, naming missing keys (FR-FND-03)


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(_settings.log_level)


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping]
    on_startup = startup
    redis_settings = redis_settings(_settings)
