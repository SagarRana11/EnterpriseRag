"""FR-GRD-13, D-0121 against real Redis: strikes in a window start a cooldown; fail open."""

import asyncio
import uuid

import pytest
from redis.asyncio import Redis

from app.core.config import load_settings
from app.modules.auth.ratelimit import Cooldown

pytestmark = pytest.mark.integration


def test_fr_grd_13_three_strikes_start_cooldown_live() -> None:
    async def go() -> tuple[list[bool], int, int, int]:
        redis = Redis.from_url(load_settings().redis_url)
        key = uuid.uuid4().hex
        cd = Cooldown(redis)
        try:
            before = await cd.remaining("itest", key)
            started = [await cd.strike("itest", key, 3, 600, 600) for _ in range(3)]
            left = await cd.remaining("itest", key)
            strike_ttl = await redis.ttl(f"cd:strike:itest:{key}")
            return started, before, left, strike_ttl
        finally:
            await redis.aclose()

    started, before, left, strike_ttl = asyncio.run(go())
    assert started == [False, False, True]
    assert before == 0 and 590 <= left <= 600
    assert strike_ttl == -2  # strikes reset once the cooldown starts


def test_fr_grd_13_strike_window_set_once_live() -> None:
    async def go() -> int:
        redis = Redis.from_url(load_settings().redis_url)
        key = uuid.uuid4().hex
        try:
            cd = Cooldown(redis)
            await cd.strike("itest", key, 3, 600, 600)
            await redis.expire(f"cd:strike:itest:{key}", 5)
            await cd.strike("itest", key, 3, 600, 600)  # must not extend the window
            return int(await redis.ttl(f"cd:strike:itest:{key}"))
        finally:
            await redis.aclose()

    assert 0 < asyncio.run(go()) <= 5


def test_fr_grd_13_unreachable_redis_fails_open() -> None:
    async def go() -> tuple[bool, int]:
        redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5)
        try:
            cd = Cooldown(redis)
            return await cd.strike("itest", "k", 1, 600, 600), await cd.remaining("itest", "k")
        finally:
            await redis.aclose()

    assert asyncio.run(go()) == (False, 0)
