"""Fixed-window rate limiter in Redis (FR-AUTH-13). Internal to the auth module."""

import math
import time
from collections.abc import Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.logging import security_logger

WINDOW_SECONDS = 60
# Last window in which fail-open was logged: one event per window, not per request.
_last_fail_open_window: int | None = None


class RateLimited(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


class RateLimiter:
    def __init__(self, redis: Redis, clock: Callable[[], float] = time.time) -> None:
        self._redis = redis
        self._clock = clock

    async def hit(self, scope: str, key: str, limit: int) -> None:
        """Count one request; raise RateLimited once `limit` is exceeded in this window."""
        now = self._clock()
        window = int(now // WINDOW_SECONDS)
        redis_key = f"rl:{scope}:{key}:{window}"
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.incr(redis_key)
                pipe.expire(redis_key, WINDOW_SECONDS)
                count, _ = await pipe.execute()
        except RedisError:
            # NFR-AUTH-05: fail open so auth keeps working; record it as a security event.
            global _last_fail_open_window
            if _last_fail_open_window != window:
                _last_fail_open_window = window
                security_logger().warning("rate_limiter_unavailable", extra={"scope": scope})
            return
        if count > limit:
            raise RateLimited(max(1, math.ceil(WINDOW_SECONDS - now % WINDOW_SECONDS)))


class Cooldown:
    """FR-GRD-13: strikes in a window start a cooldown. Fails open like `RateLimiter`."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def remaining(self, scope: str, key: str) -> int:
        """Seconds left in the cooldown; 0 when none."""
        try:
            ttl = int(await self._redis.ttl(f"cd:on:{scope}:{key}"))
        except RedisError:
            security_logger().warning("cooldown_unavailable", extra={"scope": scope})
            return 0
        return max(ttl, 0)

    async def strike(
        self, scope: str, key: str, limit: int, window_s: int, cooldown_s: int
    ) -> bool:
        """Count one strike; True when it starts a cooldown."""
        strikes = f"cd:strike:{scope}:{key}"
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.incr(strikes)
                pipe.expire(strikes, window_s, nx=True)
                count, _ = await pipe.execute()
            if count < limit:
                return False
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.set(f"cd:on:{scope}:{key}", 1, ex=cooldown_s)
                pipe.delete(strikes)
                await pipe.execute()
        except RedisError:
            security_logger().warning("cooldown_unavailable", extra={"scope": scope})
            return False
        return True
