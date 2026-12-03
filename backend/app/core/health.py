"""Dependency health checks and GET /health (FR-FND-02, FR-FND-10)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Literal

import asyncpg
import httpx
from fastapi import APIRouter, Depends, Request, Response
from neo4j import AsyncGraphDatabase
from pydantic import BaseModel
from redis.asyncio import Redis

from app.core.config import Settings

logger = logging.getLogger(__name__)

HealthCheck = Callable[[], Awaitable[None]]
"""Returns on success; raises on failure."""

Status = Literal["ok", "down"]
DEPENDENCIES = ("postgres", "qdrant", "redis", "neo4j")


class HealthResponse(BaseModel):
    status: Literal["ok", "error"]
    dependencies: dict[str, Status]


def build_checks(settings: Settings) -> dict[str, HealthCheck]:
    """Real checks. Each opens a short-lived connection so /health holds no shared state."""

    async def postgres() -> None:
        # asyncpg takes a plain DSN; strip the SQLAlchemy driver suffix.
        dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        conn = await asyncpg.connect(dsn)
        try:
            await conn.fetchval("SELECT 1")
        finally:
            await conn.close()

    async def qdrant() -> None:
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"{settings.qdrant_url.rstrip('/')}/readyz")
            resp.raise_for_status()

    async def redis() -> None:
        client = Redis.from_url(settings.redis_url)
        try:
            await client.ping()
        finally:
            await client.aclose()

    async def neo4j() -> None:
        auth = (settings.neo4j_user, settings.neo4j_password.get_secret_value())
        async with AsyncGraphDatabase.driver(settings.neo4j_url, auth=auth) as driver:
            await driver.verify_connectivity()

    return {"postgres": postgres, "qdrant": qdrant, "redis": redis, "neo4j": neo4j}


async def _run_one(name: str, check: HealthCheck, timeout_s: float) -> Status:
    try:
        await asyncio.wait_for(check(), timeout=timeout_s)
    except Exception as exc:  # any failure means down; detail is logged, never returned
        logger.warning("health check failed: %s (%s)", name, type(exc).__name__)
        return "down"
    return "ok"


async def run_checks(checks: Mapping[str, HealthCheck], timeout_s: float) -> dict[str, Status]:
    """Run all checks concurrently, each bounded by timeout_s."""
    names = list(checks)
    results = await asyncio.gather(*(_run_one(n, checks[n], timeout_s) for n in names))
    return dict(zip(names, results, strict=True))


def get_health_checks(request: Request) -> Mapping[str, HealthCheck]:
    return build_checks(request.app.state.settings)


def get_timeout(request: Request) -> float:
    timeout: float = request.app.state.settings.health_check_timeout_s
    return timeout


router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(
    response: Response,
    checks: Mapping[str, HealthCheck] = Depends(get_health_checks),  # noqa: B008
    timeout_s: float = Depends(get_timeout),  # noqa: B008
) -> HealthResponse:
    """Public (C-SEC-2 exception). Exposes only ok/down per dependency; no versions or errors."""
    deps = await run_checks(checks, timeout_s)
    healthy = all(s == "ok" for s in deps.values())
    if not healthy:
        response.status_code = 503
    return HealthResponse(status="ok" if healthy else "error", dependencies=deps)
