"""AC-FND-04 against real Postgres. Needs the stack up; run with `-m integration`."""

import asyncio
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import text

from alembic import command
from app.core.config import load_settings
from app.core.db import create_engine
from app.modules.access.schemas import unassigned_id

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]
HEAD = "0014_evaluation_feedback"


def _versions() -> list[str]:
    async def read() -> list[str]:
        engine = create_engine(load_settings())
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(text("SELECT version_num FROM alembic_version"))
                return [r[0] for r in rows]
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_ac_fnd_04_upgrade_head_then_downgrade_base() -> None:
    cfg = Config(str(BACKEND / "alembic.ini"))
    command.upgrade(cfg, "head")
    assert _versions() == [HEAD]
    command.downgrade(cfg, "base")
    assert _versions() == []
    command.upgrade(cfg, "head")
    assert _versions() == [HEAD]
    command.downgrade(cfg, "base")


def test_ac_acc_08_migration_0009_moves_existing_documents_to_unassigned() -> None:
    """FR-ACC-17: documents and Drive folders from before spec 013 belong to Unassigned
    (Super Admin only) and are `internal` after the upgrade."""
    import uuid

    from tests.integration.test_auth_schema_live import _run

    cfg = Config(str(BACKEND / "alembic.ini"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "0008_security_events")
    tenant, doc = uuid.uuid4(), uuid.uuid4()
    try:
        _run("INSERT INTO tenants (id, name) VALUES (:t, 'legacy')", {"t": tenant})
        _run(
            "INSERT INTO documents (id, tenant_id, title, source, created_by) "
            "VALUES (:d, :t, 'Old', 'upload', :u)",
            {"d": doc, "t": tenant, "u": uuid.uuid4()},
        )
        command.upgrade(cfg, "head")
        rows = _run(
            "SELECT department_ids, classification FROM documents WHERE id = :d", {"d": doc}
        )
        assert rows == [([uuid.uuid5(tenant, "unassigned")], "internal")]
        assert uuid.uuid5(tenant, "unassigned") == unassigned_id(tenant)
    finally:
        command.downgrade(cfg, "base")
