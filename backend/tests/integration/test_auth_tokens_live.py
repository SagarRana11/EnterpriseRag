"""AC-AUTH-03..05 against real Postgres: login, rotation, reuse, logout, concurrent refresh."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from alembic import command
from app.core.config import Settings, load_settings
from app.core.db import create_engine
from app.modules.auth import service
from app.modules.auth.repository import SqlAuthRepository
from tests.integration.test_auth_schema_live import CFG, _run

pytestmark = pytest.mark.integration

PASSWORD = "initial-admin-pass"  # noqa: S105 - test-only fixture


@pytest.fixture
def settings() -> Iterator[Settings]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    s = load_settings().model_copy(
        update={"admin_email": "admin@example.com", "admin_password": SecretStr(PASSWORD)}
    )
    yield s
    command.downgrade(CFG, "base")


def _with_repo[T](
    fn: Callable[[SqlAuthRepository], Awaitable[T]], engine: AsyncEngine
) -> Awaitable[T]:
    async def go() -> T:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            return await fn(SqlAuthRepository(session))

    return go()


def _call[T](settings: Settings, fn: Callable[[SqlAuthRepository], Awaitable[T]]) -> T:
    async def go() -> T:
        engine = create_engine(settings)
        try:
            await service.seed_admin(engine, settings)
            return await _with_repo(fn, engine)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_ac_auth_04_round_trip_and_reuse(settings: Settings) -> None:
    pair = _call(settings, lambda r: service.login(r, settings, "Admin@Example.com", PASSWORD))
    rotated = _call(settings, lambda r: service.refresh(r, settings, pair.refresh_token))
    me = _call(settings, lambda r: service.current_user(r, settings, rotated.access_token))
    assert me.email == "admin@example.com" and me.role == "admin"
    with pytest.raises(service.AuthError):
        _call(settings, lambda r: service.refresh(r, settings, pair.refresh_token))
    assert _run("SELECT count(*) FROM refresh_tokens WHERE revoked_at IS NULL") == [(0,)]
    rows = _run("SELECT token_hash FROM refresh_tokens")
    assert all(pair.refresh_token not in str(h) for (h,) in rows)


def test_ac_auth_05_logout_revokes(settings: Settings) -> None:
    pair = _call(settings, lambda r: service.login(r, settings, "admin@example.com", PASSWORD))
    me = _call(settings, lambda r: service.current_user(r, settings, pair.access_token))
    _call(settings, lambda r: service.logout(r, me.id, pair.refresh_token))
    with pytest.raises(service.AuthError):
        _call(settings, lambda r: service.refresh(r, settings, pair.refresh_token))


def test_ac_auth_04_concurrent_refresh_one_wins(settings: Settings) -> None:
    pair = _call(settings, lambda r: service.login(r, settings, "admin@example.com", PASSWORD))

    async def go() -> list[object]:
        engine = create_engine(settings)
        try:
            calls = [
                _with_repo(lambda r: service.refresh(r, settings, pair.refresh_token), engine)
                for _ in range(2)
            ]
            return list(await asyncio.gather(*calls, return_exceptions=True))
        finally:
            await engine.dispose()

    results = asyncio.run(go())
    assert sum(isinstance(r, service.TokenPair) for r in results) == 1
    assert sum(isinstance(r, service.AuthError) for r in results) == 1
    # Loser counts as reuse (plan.md risks): the whole family ends revoked.
    assert _run("SELECT count(*) FROM refresh_tokens WHERE revoked_at IS NULL") == [(0,)]


def test_ac_auth_09_lockout_persists(settings: Settings) -> None:
    for _ in range(5):
        with pytest.raises(service.AuthError):
            _call(settings, lambda r: service.login(r, settings, "admin@example.com", "bad pass!!"))
    rows = _run("SELECT failed_logins, locked_until IS NOT NULL FROM users")
    assert rows == [(0, True)]
    with pytest.raises(service.AuthError):
        _call(settings, lambda r: service.login(r, settings, "admin@example.com", PASSWORD))
