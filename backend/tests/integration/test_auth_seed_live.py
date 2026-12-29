"""AC-AUTH-02 / FR-AUTH-02 against real Postgres: Admin seeded once, never overwritten."""

import asyncio
import uuid
from collections.abc import Iterator

import pytest
from pydantic import SecretStr

from alembic import command
from app.core.config import Settings, load_settings
from app.core.db import create_engine
from app.modules.auth.service import TenantMissingError, seed_admin
from tests.integration.test_auth_schema_live import CFG, _run

pytestmark = pytest.mark.integration

PASSWORD = "initial-admin-pass"  # noqa: S105 - test-only fixture


@pytest.fixture
def migrated() -> Iterator[None]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    yield
    command.downgrade(CFG, "base")


def _settings(**overrides: object) -> Settings:
    base = load_settings()
    values = {"admin_email": "Admin@Example.com", "admin_password": SecretStr(PASSWORD)}
    return base.model_copy(update={**values, **overrides})


def _seed(settings: Settings) -> bool:
    async def go() -> bool:
        engine = create_engine(settings)
        try:
            return await seed_admin(engine, settings)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_ac_auth_02_admin_seeded_once(migrated: None) -> None:
    settings = _settings()
    assert _seed(settings) is True
    assert _seed(settings) is False
    rows = _run("SELECT email, role, password_hash, must_change_password FROM users")
    assert len(rows) == 1
    email, role, password_hash, must_change = rows[0]
    assert (email, role, must_change) == ("admin@example.com", "admin", False)
    assert str(password_hash).startswith("$argon2id$") and PASSWORD not in str(password_hash)


def test_ac_auth_02_existing_user_unchanged(migrated: None) -> None:
    tenant = load_settings().default_tenant_id
    _run(
        "INSERT INTO users (id, tenant_id, email, password_hash, role) "
        "VALUES (:id, :t, 'admin@example.com', 'orig', 'user')",
        {"id": uuid.uuid4(), "t": tenant},
    )
    assert _seed(_settings()) is False
    assert _run("SELECT password_hash, role FROM users") == [("orig", "user")]


def test_ac_auth_02_skipped_when_active_admin_exists(migrated: None) -> None:
    assert _seed(_settings()) is True
    assert _seed(_settings(admin_email="other@example.com")) is False
    assert _run("SELECT count(*) FROM users") == [(1,)]


def test_ac_auth_02_missing_default_tenant_fails_fast(migrated: None) -> None:
    with pytest.raises(TenantMissingError):
        _seed(_settings(default_tenant_id=uuid.uuid4()))


def test_ac_auth_02_concurrent_seeds_create_one_admin(migrated: None) -> None:
    settings = _settings()

    async def go() -> list[bool]:
        engines = [create_engine(settings) for _ in range(2)]
        try:
            return list(await asyncio.gather(*(seed_admin(e, settings) for e in engines)))
        finally:
            for e in engines:
                await e.dispose()

    assert sorted(asyncio.run(go())) == [False, True]
    assert _run("SELECT count(*) FROM users") == [(1,)]
