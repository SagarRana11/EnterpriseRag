"""FR-AGT-08 / BR-AGT-05 / AC-AGT-07 against real Postgres: conversation tables, seq order,
citations JSONB, tenant + user scoping."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from app.core.config import load_settings
from app.core.db import create_engine
from app.modules.conversation.models import Message
from app.modules.conversation.repository import SqlConversationRepository

pytestmark = pytest.mark.integration

CFG = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
T1 = uuid.UUID("00000000-0000-0000-0000-000000000001")
T2 = uuid.uuid4()
U1, U2 = uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def migrated() -> Iterator[None]:
    command.downgrade(CFG, "base")
    command.upgrade(CFG, "head")
    yield
    command.downgrade(CFG, "base")


async def _run[T](fn: Callable[[SqlConversationRepository], Awaitable[T]]) -> T:
    engine = create_engine(load_settings())
    try:
        async with AsyncSession(engine, expire_on_commit=False) as s:
            async with s.begin():
                return await fn(SqlConversationRepository(s))
    finally:
        await engine.dispose()


def test_ac_agt_07_messages_ordered_and_scoped(migrated: None) -> None:
    async def put(repo: SqlConversationRepository) -> uuid.UUID:
        conv = await repo.create(T1, U1)
        locked = await repo.get_for_update(T1, U1, conv.id)
        assert locked is not None
        await repo.add_message(locked, Message(role="user", content="hi"))
        await repo.add_message(
            locked,
            Message(
                role="assistant",
                content="hello",
                intent="small_talk",
                outcome=None,
                citations=[{"n": 1, "chunk_id": "c1", "document_id": str(uuid.uuid4())}],
            ),
        )
        return conv.id

    cid = asyncio.run(_run(put))

    async def read(repo: SqlConversationRepository) -> None:
        conv = await repo.get(T1, U1, cid)
        assert conv is not None and conv.summarized_until == 0
        msgs = await repo.messages(conv)
        assert [(m.seq, m.role, m.status) for m in msgs] == [
            (1, "user", "complete"),
            (2, "assistant", "complete"),
        ]
        assert msgs[1].citations[0]["chunk_id"] == "c1"
        assert await repo.message(T1, cid, msgs[1].id) is not None
        # BR-AGT-05: other user and other tenant see nothing.
        assert await repo.get(T1, U2, cid) is None
        assert await repo.get(T2, U1, cid) is None
        assert await repo.message(T2, cid, msgs[1].id) is None

    asyncio.run(_run(read))
