"""AC-AUTH-10 / NFR-AUTH-05 against real Redis: window counting, TTL, fail open."""

import asyncio
import uuid

import pytest
from redis.asyncio import Redis

from app.core.config import load_settings
from app.modules.auth.ratelimit import RateLimited, RateLimiter

pytestmark = pytest.mark.integration


def test_ac_auth_10_limit_and_ttl_live() -> None:
    async def go() -> tuple[int, int]:
        redis = Redis.from_url(load_settings().redis_url)
        key = uuid.uuid4().hex
        clock = lambda: 1_000_040.0  # noqa: E731 - fixed point 20 s into a window
        limiter = RateLimiter(redis, clock)
        try:
            for _ in range(20):
                await limiter.hit("itest", key, 20)
            with pytest.raises(RateLimited) as exc:
                await limiter.hit("itest", key, 20)
            ttl = await redis.ttl(f"rl:itest:{key}:{int(1_000_040 // 60)}")
            return exc.value.retry_after, ttl
        finally:
            await redis.aclose()

    retry_after, ttl = asyncio.run(go())
    assert retry_after == 40 and 0 < ttl <= 60


def test_nfr_auth_05_unreachable_redis_fails_open() -> None:
    async def go() -> None:
        redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5)
        try:
            for _ in range(25):
                await RateLimiter(redis).hit("itest", "k", 20)
        finally:
            await redis.aclose()

    asyncio.run(go())
