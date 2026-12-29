"""Online evaluation gauges (FR-EVL-15): rolling means of the sampled scores for Grafana. The
worker stores scores; the API refreshes these gauges from Postgres in a background loop, since
Prometheus scrapes only the API (D-0160). Labels are fixed names only."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from prometheus_client import Gauge

from app.core.metrics import REGISTRY

log = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)
REFRESH_S = 60.0

ONLINE_SCORE = Gauge(
    "eval_online_score",
    "Rolling 24 h mean of sampled online evaluation scores.",
    ["metric"],
    registry=REGISTRY,
)

MeansReader = Callable[[datetime], Awaitable[dict[str, float | None]]]


async def refresh_once(read: MeansReader, now: datetime | None = None) -> None:
    means = await read((now or datetime.now(UTC)) - WINDOW)
    for metric, value in means.items():
        if value is not None:
            ONLINE_SCORE.labels(metric=metric).set(value)


async def refresh_forever(read: MeansReader, every_s: float = REFRESH_S) -> None:
    while True:
        try:
            await refresh_once(read)
        except Exception as exc:  # noqa: BLE001  # metrics never take the API down
            log.warning("eval_gauge_refresh_failed", extra={"cause": type(exc).__name__})
        await asyncio.sleep(every_s)
