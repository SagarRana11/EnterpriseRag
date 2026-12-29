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


def test_ac_auth_07_user_management_live(settings: Settings) -> None:
    pair = _call(settings, lambda r: service.login(r, settings, "admin@example.com", PASSWORD))
    admin = _call(settings, lambda r: service.current_user(r, settings, pair.access_token))
    temp = "temporary pass 1"  # noqa: S105 - test-only
    created = _call(
        settings, lambda r: service.create_user(r, admin, "New@Example.com", temp, "user")
    )
    assert created.must_change_password and created.is_active
    with pytest.raises(service.ConflictError):
        _call(settings, lambda r: service.create_user(r, admin, "new@example.com", temp, "user"))
    users = _call(settings, lambda r: service.list_users(r, admin))
    assert [u.email for u in users] == ["admin@example.com", "new@example.com"]
    with pytest.raises(service.ConflictError):
        _call(
            settings, lambda r: service.update_user(r, admin, admin.id, role="user", is_active=None)
        )
    out = _call(
        settings, lambda r: service.update_user(r, admin, created.id, role=None, is_active=False)
    )
    assert out.is_active is False
    _call(settings, lambda r: service.reset_password(r, admin, created.id, "another temp pass"))
    assert _run(
        "SELECT is_active, must_change_password FROM users WHERE email = 'new@example.com'"
    ) == [(False, True)]


def test_ac_auth_08_change_password_live(settings: Settings) -> None:
    old = _call(settings, lambda r: service.login(r, settings, "admin@example.com", PASSWORD))
    me = _call(settings, lambda r: service.current_user(r, settings, old.access_token))
    new = "brand new password"  # noqa: S105 - test-only
    fresh = _call(settings, lambda r: service.change_password(r, settings, me, PASSWORD, new))
    with pytest.raises(service.AuthError):
        _call(settings, lambda r: service.refresh(r, settings, old.refresh_token))
    # Reuse detection above revoked the family too; a new login with the new password works.
    _call(settings, lambda r: service.login(r, settings, "admin@example.com", new))
    assert fresh.refresh_token != old.refresh_token
    assert _run("SELECT must_change_password FROM users") == [(False,)]


def test_br_auth_03_concurrent_mutual_demotion_one_wins(settings: Settings) -> None:
    pair = _call(settings, lambda r: service.login(r, settings, "admin@example.com", PASSWORD))
    a = _call(settings, lambda r: service.current_user(r, settings, pair.access_token))
    temp = "temporary pass 1"  # noqa: S105 - test-only
    b_out = _call(settings, lambda r: service.create_user(r, a, "b@example.com", temp, "admin"))
    b = a.model_copy(update={"id": b_out.id, "email": b_out.email})

    async def go() -> list[object]:
        engine = create_engine(settings)
        try:

            def demote(
                x: service.CurrentUser, y: service.CurrentUser
            ) -> Awaitable[service.UserOut]:
                return _with_repo(
                    lambda r: service.update_user(r, x, y.id, role="user", is_active=None),
                    engine,
                )

            calls = [demote(a, b), demote(b, a)]
            return list(await asyncio.gather(*calls, return_exceptions=True))
        finally:
            await engine.dispose()

    results = asyncio.run(go())
    assert sum(isinstance(r, service.ConflictError) for r in results) == 1, results
    assert _run("SELECT count(*) FROM users WHERE role = 'admin'") == [(1,)]
