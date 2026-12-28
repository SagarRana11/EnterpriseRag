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
HEAD = "0017_injection_review"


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


def test_ac_rrv_06_migration_0017_keeps_rows_and_reverses() -> None:
    import uuid

    from tests.integration.test_auth_schema_live import _run

    cfg = Config(str(BACKEND / "alembic.ini"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "0016_graphrag")
    tenant, doc, version = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    risk = "SELECT injection_risk, injection_reason FROM document_versions WHERE id = :v"
    finding = [("suspicious", "not judged: judge cap reached")]
    try:
        _run("INSERT INTO tenants (id, name) VALUES (:t, 'legacy')", {"t": tenant})
        _run(
            "INSERT INTO documents (id, tenant_id, title, source, created_by, department_ids) "
            "VALUES (:d, :t, 'Old', 'upload', :u, ARRAY[CAST(:u AS uuid)])",
            {"d": doc, "t": tenant, "u": uuid.uuid4()},
        )
        _run(
            "INSERT INTO document_versions (id, tenant_id, document_id, version, object_key, "
            "filename, mime_type, size_bytes, sha256, status, injection_risk, injection_reason) "
            "VALUES (:v, :t, :d, 1, 'k', 'a.txt', 'text/plain', 1, 'x', 'ready', 'suspicious', "
            "'not judged: judge cap reached')",
            {"v": version, "t": tenant, "d": doc},
        )
        command.upgrade(cfg, "head")
        assert _run(risk, {"v": version}) == finding
        assert _run(
            "SELECT injection_incomplete, injection_reviewed_at, injection_reviewed_by "
            "FROM document_versions WHERE id = :v",
            {"v": version},
        ) == [(False, None, None)]
        command.downgrade(cfg, "0016_graphrag")
        assert _run(risk, {"v": version}) == finding
    finally:
        command.downgrade(cfg, "base")
