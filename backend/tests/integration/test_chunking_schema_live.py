"""FR-CHK-07 against real Postgres: chunk_index_state table, constraints, repository,
tenant filtering (NFR-CHK-01), downgrade."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import load_settings
from app.core.db import create_engine
from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.repository import SqlChunkingRepository
from app.modules.chunking.schemas import IndexStatus

pytestmark = pytest.mark.integration

CFG = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
T1 = uuid.UUID("00000000-0000-0000-0000-000000000001")
T2 = uuid.uuid4()


@pytest.fixture
def migrated() -> Iterator[None]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    yield
    command.downgrade(CFG, "base")


def _state(tenant: uuid.UUID, status: str = IndexStatus.PENDING) -> ChunkIndexState:
    return ChunkIndexState(
        document_id=uuid.uuid4(), tenant_id=tenant, status=status, chunk_count=0, attempts=0
    )


async def _session_run[T](fn: Callable[[SqlChunkingRepository, AsyncSession], Awaitable[T]]) -> T:
    engine = create_engine(load_settings())
    try:
        async with AsyncSession(engine, expire_on_commit=False) as s:
            async with s.begin():
                return await fn(SqlChunkingRepository(s), s)
    finally:
        await engine.dispose()


def test_fr_chk_07_repository_round_trip_and_tenant_filter(migrated: None) -> None:
    a, b = _state(T1), _state(T2, IndexStatus.INDEXED)

    async def put(repo: SqlChunkingRepository, s: AsyncSession) -> None:
        await repo.add(a)
        await repo.add(b)

    asyncio.run(_session_run(put))

    async def read(
        repo: SqlChunkingRepository, s: AsyncSession
    ) -> tuple[
        ChunkIndexState | None,
        ChunkIndexState | None,
        list[ChunkIndexState],
        ChunkIndexState | None,
    ]:
        return (
            await repo.state(T1, a.document_id),
            await repo.state(T2, a.document_id),  # NFR-CHK-01: other tenant sees nothing
            await repo.states(T1, [a.document_id, b.document_id]),
            await repo.state_for_update(T2, b.document_id),
        )

    mine, other, listed, locked = asyncio.run(_session_run(read))
    assert mine is not None and mine.status == "pending" and mine.chunk_count == 0
    assert mine.chunker_version == 1  # FR-CK2-10: rows before spec 016 count as version 1
    assert other is None
    assert [x.document_id for x in listed] == [a.document_id]
    assert locked is not None

    async def remove(
        repo: SqlChunkingRepository, s: AsyncSession
    ) -> tuple[ChunkIndexState | None, ChunkIndexState | None]:
        await repo.remove(T2, a.document_id)  # wrong tenant: no effect
        await repo.remove(T1, a.document_id)
        return await repo.state(T1, a.document_id), await repo.state(T2, b.document_id)

    gone, kept = asyncio.run(_session_run(remove))
    assert gone is None and kept is not None


def test_fr_chk_07_stuck_lists_old_pending_and_indexing_only(migrated: None) -> None:
    rows = [_state(T1, s) for s in IndexStatus]

    async def put(repo: SqlChunkingRepository, s: AsyncSession) -> list[uuid.UUID]:
        for r in rows:
            await repo.add(r)
        await s.execute(text("UPDATE chunk_index_state SET updated_at = now() - interval '1 hour'"))
        return [x.document_id for x in await repo.stuck(datetime.now(UTC) - timedelta(minutes=30))]

    stuck = asyncio.run(_session_run(put))
    assert set(stuck) == {rows[0].document_id, rows[1].document_id}


@pytest.mark.parametrize(
    ("column", "value"), [("status", "'ready'"), ("chunk_count", "-1"), ("attempts", "-1")]
)
def test_fr_chk_07_check_constraints(migrated: None, column: str, value: str) -> None:
    async def go(repo: SqlChunkingRepository, s: AsyncSession) -> None:
        await repo.add(_state(T1))
        # Test-only literals from the parametrize list above.
        await s.execute(text(f"UPDATE chunk_index_state SET {column} = {value}"))  # noqa: S608

    with pytest.raises(IntegrityError):
        asyncio.run(_session_run(go))


def test_fr_chk_07_downgrade_drops_table(migrated: None) -> None:
    command.downgrade(CFG, "0004_gdrive_sync")

    async def go() -> object:
        engine = create_engine(load_settings())
        try:
            async with engine.connect() as c:
                return await c.scalar(text("SELECT to_regclass('chunk_index_state')"))
        finally:
            await engine.dispose()

    assert asyncio.run(go()) is None
