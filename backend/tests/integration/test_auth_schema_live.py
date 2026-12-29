"""AC-AUTH-01 against real Postgres: auth tables, default tenant, email uniqueness, downgrade."""

import asyncio
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from alembic import command
from app.core.config import load_settings
from app.core.db import create_engine

pytestmark = pytest.mark.integration

CFG = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))


def _run(sql: str, params: dict[str, object] | None = None) -> list[tuple[object, ...]]:
    async def go() -> list[tuple[object, ...]]:
        engine = create_engine(load_settings())
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(sql), params or {})
                return [tuple(r) for r in result] if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(go())


@pytest.fixture
def migrated() -> Iterator[None]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    yield
    command.downgrade(CFG, "base")


def _insert_user(tenant: uuid.UUID, email: str) -> None:
    _run(
        "INSERT INTO users (id, tenant_id, email, password_hash, role) "
        "VALUES (:id, :t, :e, 'h', 'user')",
        {"id": uuid.uuid4(), "t": tenant, "e": email},
    )


def test_ac_auth_01_default_tenant_seeded(migrated: None) -> None:
    rows = _run("SELECT id, name FROM tenants")
    assert rows == [(load_settings().default_tenant_id, "default")]


def test_ac_auth_01_email_unique_per_tenant_case_insensitive(migrated: None) -> None:
    tenant = load_settings().default_tenant_id
    _insert_user(tenant, "a@example.com")
    with pytest.raises(IntegrityError):
        _insert_user(tenant, "A@Example.com")


def test_ac_auth_01_role_restricted(migrated: None) -> None:
    with pytest.raises(DBAPIError, match="user_role"):
        _run(
            "INSERT INTO users (id, tenant_id, email, password_hash, role) "
            "VALUES (:id, :t, 'b@example.com', 'h', 'root')",
            {"id": uuid.uuid4(), "t": load_settings().default_tenant_id},
        )


def test_ac_auth_01_downgrade_removes_tables_and_enum(migrated: None) -> None:
    command.downgrade(CFG, "0001_baseline")
    tables = _run(
        "SELECT table_name FROM information_schema.tables "
        # Own schema only: the stack's Langfuse has its own `langfuse.users` (TD-0036).
        "WHERE table_schema = current_schema() "
        "AND table_name IN ('tenants','users','refresh_tokens')"
    )
    enums = _run("SELECT 1 FROM pg_type WHERE typname = 'user_role'")
    assert tables == [] and enums == []
