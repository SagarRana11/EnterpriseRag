"""Spec 020 against real Postgres: expired conversations go with everything kept about their
messages; used ones, and test questions made from them, stay (AC-OPS-01, AC-OPS-02)."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.db import create_engine
from app.modules.conversation.jobs import retention_job
from app.modules.conversation.models import Conversation, Message
from app.modules.conversation.repository import SqlConversationRepository
from app.modules.conversation.retention import plan_retention, run_retention
from app.modules.evaluation import service as evaluation
from app.modules.evaluation.models import Draft, Feedback, OnlineScore
from app.modules.evaluation.repository import SqlEvaluationRepository
from tests.integration.test_auth_tokens_live import settings

__all__ = ["settings"]  # pytest fixture re-export

pytestmark = pytest.mark.integration

T, U = uuid.uuid4(), uuid.uuid4()
NOW = datetime.now(UTC)


async def _conversation(s: AsyncSession, started: int, last: int | None) -> tuple[Any, Any]:
    """A conversation begun `started` days ago, with one answer `last` days ago."""
    repo = SqlConversationRepository(s)
    conv = await repo.create(T, U)
    msg = None
    if last is not None:
        msg = await repo.add_message(conv, Message(role="assistant", content="a"))
        await s.execute(
            update(Message)
            .where(Message.id == msg.id)
            .values(created_at=NOW - timedelta(days=last))
        )
        for status in ("pending", "rejected", "approved"):
            s.add(
                Draft(
                    tenant_id=T,
                    source="feedback",
                    source_ref=str(msg.id),
                    type="exact_id",
                    question=status,
                    evidence=[],
                    status=status,
                )
            )
        s.add(
            Feedback(tenant_id=T, user_id=U, conversation_id=conv.id, message_id=msg.id, rating=-1)
        )
        s.add(OnlineScore(message_id=msg.id, tenant_id=T, detail={}))
    await s.execute(
        update(Conversation)
        .where(Conversation.id == conv.id)
        .values(created_at=NOW - timedelta(days=started))
    )
    await s.commit()
    return conv.id, msg.id if msg else None


def _ctx(engine: AsyncEngine, days: int = 90) -> dict[str, Any]:
    async def forget(ids: list[uuid.UUID]) -> int:
        async with AsyncSession(engine) as s:
            return await evaluation.forget_messages(SqlEvaluationRepository(s), ids)

    return {"db_engine": engine, "conversation_retention_days": days, "forget_messages": forget}


def _run(settings: Settings, body: Any) -> None:
    async def go() -> None:
        engine = create_engine(settings)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as s:
                await body(engine, s)
        finally:
            await engine.dispose()

    asyncio.run(go())


def test_ac_ops_01_02_expired_conversations_go_with_their_traces(settings: Settings) -> None:
    async def body(engine: AsyncEngine, s: AsyncSession) -> None:
        old, old_msg = await _conversation(s, 200, 91)
        empty, _ = await _conversation(s, 91, None)
        used, used_msg = await _conversation(s, 200, 89)  # begun long ago, still in use
        fresh, _ = await _conversation(s, 0, None)

        assert await retention_job(_ctx(engine)) == 2
        assert set(await s.scalars(select(Conversation.id))) == {used, fresh}
        assert set(await s.scalars(select(Message.id))) == {used_msg}
        assert list(await s.scalars(select(Feedback.message_id))) == [used_msg]
        assert list(await s.scalars(select(OnlineScore.message_id))) == [used_msg]
        left = select(Draft.question).where(Draft.source_ref == str(old_msg))
        assert list(await s.scalars(left)) == ["approved"]
        assert await s.scalar(select(func.count()).select_from(Draft)) == 4
        assert await retention_job(_ctx(engine)) == 0

    _run(settings, body)


def test_ac_ops_02_a_conversation_used_after_the_plan_is_kept(settings: Settings) -> None:
    async def body(engine: AsyncEngine, s: AsyncSession) -> None:
        conv, msg = await _conversation(s, 200, 91)
        repo = SqlConversationRepository(s)
        plan = await plan_retention(repo, NOW, 90)
        assert plan.conversations == [conv]
        async with AsyncSession(engine, expire_on_commit=False) as other:
            theirs = SqlConversationRepository(other)
            locked = await theirs.get_for_update(T, U, conv)
            assert locked is not None
            await theirs.add_message(locked, Message(role="user", content="again"))
            await other.commit()

        assert await run_retention(repo, plan, _ctx(engine)["forget_messages"]) == 0
        assert list(await s.scalars(select(Feedback.message_id))) == [msg]  # BR-OPS-01
        assert await s.scalar(select(func.count()).select_from(Message)) == 2

    _run(settings, body)
