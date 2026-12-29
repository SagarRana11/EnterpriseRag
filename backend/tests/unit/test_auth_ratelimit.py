"""AC-AUTH-10 / FR-AUTH-13 / NFR-AUTH-05: fixed-window limiter, 429 + Retry-After, fail open."""

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.modules.auth import api, ratelimit, service
from app.modules.auth.ratelimit import RateLimited, RateLimiter
from tests.unit.auth_fakes import PASSWORD, FakeRepo, make_user, settings, sync

T0 = 1_000_040.0  # 20 s into a minute window (1_000_020 is a boundary)


class FakePipeline:
    def __init__(self, redis: "FakeRedis") -> None:
        self.redis, self.ops = redis, []  # type: ignore[var-annotated]

    def incr(self, key: str) -> "FakePipeline":
        self.ops.append(("incr", key))
        return self

    def expire(self, key: str, seconds: int) -> "FakePipeline":
        self.ops.append(("expire", key, seconds))
        return self

    async def execute(self) -> list[Any]:
        if self.redis.down:
            raise RedisConnectionError("down")
        out: list[Any] = []
        for op in self.ops:
            if op[0] == "incr":
                self.redis.data[op[1]] = self.redis.data.get(op[1], 0) + 1
                out.append(self.redis.data[op[1]])
            else:
                self.redis.ttl[op[1]] = op[2]
                out.append(True)
        return out

    async def __aenter__(self) -> "FakePipeline":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, int] = {}
        self.ttl: dict[str, int] = {}
        self.down = False

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        return FakePipeline(self)


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@sync
async def test_ac_auth_10_21st_request_limited_with_retry_after() -> None:
    redis, clock = FakeRedis(), Clock(T0)
    limiter = RateLimiter(redis, clock)  # type: ignore[arg-type]
    for _ in range(20):
        await limiter.hit("user", "u1", 20)
    with pytest.raises(RateLimited) as exc:
        await limiter.hit("user", "u1", 20)
    assert exc.value.retry_after == 40
    key = f"rl:user:u1:{int(T0 // 60)}"
    assert redis.data[key] == 21 and redis.ttl[key] == 60


@sync
async def test_ac_auth_10_new_window_resets() -> None:
    redis, clock = FakeRedis(), Clock(T0)
    limiter = RateLimiter(redis, clock)  # type: ignore[arg-type]
    for _ in range(20):
        await limiter.hit("user", "u1", 20)
    clock.t += 40
    await limiter.hit("user", "u1", 20)


@sync
async def test_ac_auth_10_keys_are_independent() -> None:
    limiter = RateLimiter(FakeRedis(), Clock(T0))  # type: ignore[arg-type]
    for _ in range(20):
        await limiter.hit("user", "u1", 20)
    await limiter.hit("user", "u2", 20)
    await limiter.hit("login", "u1", 20)


@sync
async def test_nfr_auth_05_redis_down_fails_open_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    redis = FakeRedis()
    redis.down = True
    limiter = RateLimiter(redis, Clock(T0))  # type: ignore[arg-type]
    ratelimit._last_fail_open_window = None
    with caplog.at_level(logging.WARNING, logger="security"):
        for _ in range(30):
            await limiter.hit("user", "u1", 20)
    # One event per window, not one per request.
    assert sum(r.name == "security" for r in caplog.records) == 1


@pytest.fixture
def limited() -> Iterator[tuple[TestClient, FakeRedis]]:
    app = FastAPI()
    app.include_router(api.router)
    redis = FakeRedis()
    limiter = RateLimiter(redis, Clock(T0))  # type: ignore[arg-type]
    repo = FakeRepo(make_user())
    app.dependency_overrides[service.get_repo] = lambda: repo
    app.dependency_overrides[service.get_settings] = settings
    app.dependency_overrides[service.get_rate_limiter] = lambda: limiter
    with TestClient(app) as c:
        yield c, redis


def test_ac_auth_10_login_per_ip_limit(limited: tuple[TestClient, FakeRedis]) -> None:
    c, _ = limited
    body = {"email": "user@example.com", "password": "wrong password!"}
    codes = [c.post("/auth/login", json=body).status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
    r = c.post("/auth/login", json={**body, "password": PASSWORD})
    assert r.status_code == 429 and r.headers["retry-after"] == "40"


def test_ac_auth_10_per_user_limit_on_authenticated_routes(
    limited: tuple[TestClient, FakeRedis],
) -> None:
    c, _ = limited
    token = c.post("/auth/login", json={"email": "user@example.com", "password": PASSWORD}).json()[
        "access_token"
    ]
    h = {"Authorization": f"Bearer {token}"}
    codes = [c.get("/auth/me", headers=h).status_code for _ in range(21)]
    assert codes[:20] == [200] * 20 and codes[20] == 429


def test_nfr_auth_05_redis_down_requests_still_served(
    limited: tuple[TestClient, FakeRedis],
) -> None:
    c, redis = limited
    redis.down = True
    for _ in range(15):
        r = c.post("/auth/login", json={"email": "user@example.com", "password": PASSWORD})
        assert r.status_code == 200


def test_ac_auth_10_invalid_token_does_not_consume_user_quota(
    limited: tuple[TestClient, FakeRedis],
) -> None:
    c, redis = limited
    for _ in range(5):
        assert c.get("/auth/me", headers={"Authorization": "Bearer junk"}).status_code == 401
    assert not any(k.startswith("rl:user:") for k in redis.data)
