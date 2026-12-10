"""FR-CHK-07 / NFR-CHK-05: index state model, schema and module boundary."""

import ast
import uuid
from pathlib import Path

from sqlalchemy import CheckConstraint, Table

from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.schemas import IndexState, IndexStatus

MIGRATION = Path(__file__).resolve().parents[2] / "alembic/versions/0005_chunk_index.py"
CHUNKING = Path(__file__).resolve().parents[2] / "app/modules/chunking"


def test_fr_chk_07_statuses() -> None:
    assert [s.value for s in IndexStatus] == ["pending", "indexing", "indexed", "failed"]


def test_fr_chk_07_migration_check_matches_enum() -> None:
    # The migration hard-codes the status list; it must match the enum the model uses.
    text = MIGRATION.read_text()
    assert "status IN ('pending', 'indexing', 'indexed', 'failed')" in text
    table = ChunkIndexState.__table__
    assert isinstance(table, Table)
    model_ck = next(c for c in table.constraints if c.name == "ck_chunk_index_state_status")
    assert isinstance(model_ck, CheckConstraint)
    assert str(model_ck.sqltext) == "status IN ('pending', 'indexing', 'indexed', 'failed')"


def test_fr_chk_07_state_from_model() -> None:
    from datetime import UTC, datetime

    row = ChunkIndexState(
        document_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        status=IndexStatus.FAILED,
        indexed_version_id=None,
        indexed_version=None,
        target_version_id=uuid.uuid4(),
        chunk_count=0,
        error="embedding service unavailable",
        attempts=4,
        updated_at=datetime.now(UTC),
    )
    state = IndexState.model_validate(row)
    assert state.status is IndexStatus.FAILED
    assert state.error == "embedding service unavailable"


def test_nfr_chk_05_no_foreign_keys_into_other_modules() -> None:
    assert not ChunkIndexState.__table__.foreign_keys


def test_nfr_chk_05_chunking_imports_ingestion_only_via_public_api() -> None:
    for path in CHUNKING.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                parts = node.module.split(".")
                if parts[:2] == ["app", "modules"] and parts[2] != "chunking":
                    assert parts[3:4] in (["service"], ["schemas"]), (path.name, node.module)
