"""FR-ING-01, FR-ING-06, NFR-ING-01 against real Postgres: ingestion tables, constraints,
status lifecycle values, tenant columns, downgrade."""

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
TABLES = ("documents", "document_versions", "gdrive_connections", "gdrive_folders")
TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")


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


def _doc(source: str = "upload", ref: str | None = None) -> uuid.UUID:
    doc_id = uuid.uuid4()
    _run(
        "INSERT INTO documents (id, tenant_id, title, source, source_ref, created_by) "
        "VALUES (:id, :t, 'T', :s, :r, :u)",
        {"id": doc_id, "t": TENANT, "s": source, "r": ref, "u": uuid.uuid4()},
    )
    return doc_id


def _version(doc: uuid.UUID, version: int = 1, size: int = 10) -> uuid.UUID:
    vid = uuid.uuid4()
    params: dict[str, object] = {"id": vid, "t": TENANT, "d": doc, "v": version, "size": size}
    _run(
        "INSERT INTO document_versions "
        "(id, tenant_id, document_id, version, object_key, filename, mime_type, size_bytes, sha256)"
        " VALUES (:id, :t, :d, :v, 'k', 'f.pdf', 'application/pdf', :size, :sha)",
        {"sha": "a" * 64, **params},
    )
    return vid


def test_fr_ing_01_version_defaults(migrated: None) -> None:
    vid = _version(_doc())
    rows = _run(
        "SELECT status, attempts, pii_entities FROM document_versions WHERE id = :id", {"id": vid}
    )
    assert rows == [("pending", 0, [])]


def test_fr_ing_01_version_numbers_unique_per_document(migrated: None) -> None:
    doc = _doc()
    _version(doc, 1)
    _version(doc, 2)
    with pytest.raises(IntegrityError):
        _version(doc, 2)


@pytest.mark.parametrize(("version", "size"), [(0, 10), (1, -1)])
def test_fr_ing_01_check_constraints(migrated: None, version: int, size: int) -> None:
    with pytest.raises(IntegrityError):
        _version(_doc(), version, size)


def test_fr_ing_01_gdrive_source_ref_unique_per_tenant(migrated: None) -> None:
    _doc("gdrive", "file-1")
    _doc("upload", "file-1")  # uploads are not covered by the partial index
    with pytest.raises(IntegrityError):
        _doc("gdrive", "file-1")


def test_fr_ing_01_active_version_cleared_when_version_deleted(migrated: None) -> None:
    doc = _doc()
    vid = _version(doc)
    _run("UPDATE documents SET active_version_id = :v WHERE id = :d", {"v": vid, "d": doc})
    _run("DELETE FROM document_versions WHERE id = :v", {"v": vid})
    assert _run("SELECT active_version_id FROM documents WHERE id = :d", {"d": doc}) == [(None,)]


def test_fr_ing_06_status_values_restricted(migrated: None) -> None:
    labels = _run(
        "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
        "WHERE t.typname = 'document_version_status' ORDER BY e.enumsortorder"
    )
    assert [r[0] for r in labels] == [
        "pending",
        "processing",
        "ready",
        "failed",
        "quarantined",
        "rejected",
        "awaiting_review",
    ]
    vid = _version(_doc())
    with pytest.raises(DBAPIError, match="document_version_status"):
        _run("UPDATE document_versions SET status = 'done' WHERE id = :v", {"v": vid})


def test_nfr_ing_01_every_table_has_non_null_tenant_id(migrated: None) -> None:
    rows = _run(
        "SELECT table_name, is_nullable FROM information_schema.columns "
        "WHERE column_name = 'tenant_id' AND table_name = ANY(:t)",
        {"t": list(TABLES)},
    )
    assert sorted(rows) == sorted((t, "NO") for t in TABLES)


def test_fr_ing_01_one_gdrive_connection_per_tenant(migrated: None) -> None:
    sql = (
        "INSERT INTO gdrive_connections (id, tenant_id, encrypted_refresh_token, account_email,"
        " created_by) VALUES (:id, :t, :tok, 'a@example.com', :u)"
    )
    _run(sql, {"id": uuid.uuid4(), "t": TENANT, "tok": b"x", "u": uuid.uuid4()})
    with pytest.raises(IntegrityError):
        _run(sql, {"id": uuid.uuid4(), "t": TENANT, "tok": b"y", "u": uuid.uuid4()})


def test_fr_ing_01_downgrade_removes_tables_and_enums(migrated: None) -> None:
    command.downgrade(CFG, "0002_auth")
    tables = _run(
        "SELECT table_name FROM information_schema.tables WHERE table_name = ANY(:t)",
        {"t": list(TABLES)},
    )
    enums = _run(
        "SELECT typname FROM pg_type "
        "WHERE typname IN ('document_source', 'document_version_status')"
    )
    assert tables == [] and enums == []
    assert _run("SELECT count(*) FROM tenants") == [(1,)]  # auth data untouched


def test_fr_ing_01_attempts_cannot_be_negative(migrated: None) -> None:
    vid = _version(_doc())
    with pytest.raises(IntegrityError):
        _run("UPDATE document_versions SET attempts = -1 WHERE id = :v", {"v": vid})


def test_fr_ing_01_drive_folder_unique_per_tenant(migrated: None) -> None:
    conn = uuid.uuid4()
    _run(
        "INSERT INTO gdrive_connections (id, tenant_id, encrypted_refresh_token, account_email,"
        " created_by) VALUES (:id, :t, :tok, 'a@example.com', :u)",
        {"id": conn, "t": TENANT, "tok": b"x", "u": uuid.uuid4()},
    )
    sql = (
        "INSERT INTO gdrive_folders (id, tenant_id, connection_id, folder_id, name)"
        " VALUES (:id, :t, :c, 'folder-1', 'F')"
    )
    _run(sql, {"id": uuid.uuid4(), "t": TENANT, "c": conn})
    with pytest.raises(IntegrityError):
        _run(sql, {"id": uuid.uuid4(), "t": TENANT, "c": conn})
