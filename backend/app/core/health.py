import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, Request, Response
from neo4j import AsyncGraphDatabase
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.config import Settings
from app.core.db import create_engine

logger = logging.getLogger(__name__)

HealthCheck = Callable[[], Awaitable[None]]
"""Returns on success; raises on failure."""

Status = Literal["ok", "down"]
DEPENDENCIES = ("postgres", "qdrant", "redis", "neo4j")


class HealthResponse(BaseModel):
    status: Literal["ok", "error"]
    dependencies: dict[str, Status]


def build_checks(settings: Settings) -> dict[str, HealthCheck]:
    async def postgres() -> None:
        engine = create_engine(settings)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        finally:
            await engine.dispose()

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
    except Exception as exc:  # detail is logged, never returned (spec 001 Security)
        logger.warning("health check failed: %s (%s)", name, type(exc).__name__)
        return "down"
    return "ok"


async def run_checks(checks: Mapping[str, HealthCheck], timeout_s: float) -> dict[str, Status]:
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
    checks: Mapping[str, HealthCheck] = Depends(get_health_checks),  # noqa: B008  # FastAPI DI idiom
    timeout_s: float = Depends(get_timeout),  # noqa: B008  # FastAPI DI idiom
) -> HealthResponse:
    # Public (C-SEC-2); exposes only ok/down, never errors or versions (spec 001 Security).
    deps = await run_checks(checks, timeout_s)
    healthy = all(s == "ok" for s in deps.values())
    if not healthy:
        response.status_code = 503
    return HealthResponse(status="ok" if healthy else "error", dependencies=deps)
