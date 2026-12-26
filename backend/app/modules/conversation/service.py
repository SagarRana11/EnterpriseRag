"""Public service interface of the conversation module (FR-AGT-08..10, FR-AGT-12, D-0101).

A turn: lock the conversation, save the user message (so it survives a crash), build memory,
run the agent, relay step/token/error events as SSE, then save the assistant message with its
internal citations and refresh the rolling summary. Citations never leave in the stream.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ai.llm import LLM
from app.core.config import Settings
from app.modules.access.schemas import Scope
from app.modules.agent.schemas import (
    LLM_DOWN_TEXT,
    AgentEvent,
    DoneEvent,
    ErrorEvent,
    HistoryTurn,
    StepEvent,
    TokenEvent,
    TraceEvent,
    TurnInput,
)
from app.modules.auth.schemas import CurrentUser
from app.modules.conversation.memory import MemoryMessage, build_memory, refresh_summary
from app.modules.conversation.models import Conversation, Message
from app.modules.conversation.repository import SqlConversationRepository
from app.modules.conversation.schemas import (
    AdminConversationOut,
    ConversationOut,
    MessageCitationsOut,
    MessageOut,
    MessageStatus,
    Role,
    TurnReview,
)

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class Agent(Protocol):
    def run_turn(self, turn: TurnInput) -> AsyncIterator[AgentEvent]: ...


class ConversationNotFound(LookupError):
    pass


def sse(event: str, data: dict[str, object]) -> str:
    return (
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
    )


def _mem(messages: list[Message]) -> list[MemoryMessage]:
    return [MemoryMessage(m.seq, Role(m.role), m.content) for m in messages]


def _message_out(m: Message) -> MessageOut:
    return MessageOut(
        id=m.id,
        role=Role(m.role),
        content=m.content,
        status=MessageStatus(m.status),
        created_at=m.created_at,
    )


class ConversationService:
    def __init__(
        self,
        sessions: SessionFactory,
        agent: Agent,
        llm: LLM,
        settings: Settings,
    ) -> None:
        self._sessions = sessions
        self._agent = agent
        self._llm = llm
        self._settings = settings
        # Summary refreshes run after the stream closes (latency, D-0110); one per conversation.
        self._refreshing: dict[uuid.UUID, asyncio.Task[None]] = {}

    async def create(self, user: CurrentUser) -> ConversationOut:
        async with self._sessions() as s:
            conv = await SqlConversationRepository(s).create(user.tenant_id, user.id)
            await s.commit()
            return ConversationOut(id=conv.id, created_at=conv.created_at)

    async def history(self, user: CurrentUser, conversation_id: uuid.UUID) -> list[MessageOut]:
        async with self._sessions() as s:
            repo = SqlConversationRepository(s)
            conv = await repo.get(user.tenant_id, user.id, conversation_id)
            if conv is None:
                raise ConversationNotFound
            return [_message_out(m) for m in await repo.messages(conv)]

    async def citations(
        self,
        admin: CurrentUser,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
        scope: Scope,
    ) -> MessageCitationsOut:
        """FR-AGT-12: Admin, own tenant, any user's conversation. FR-ACC-13: a citation from
        a department outside the reader's current `scope` is returned as `restricted`, with
        no title or text. Citations saved before spec 013 carry no department and stay
        readable to the Admin."""
        async with self._sessions() as s:
            msg = await SqlConversationRepository(s).message(
                admin.tenant_id, conversation_id, message_id
            )
            if msg is None:
                raise ConversationNotFound
            allowed = {str(d) for d in scope.department_ids}
            return MessageCitationsOut(
                message_id=msg.id,
                intent=msg.intent,
                outcome=msg.outcome,
                citations=[
                    c
                    if c.get("department_id") is None or c["department_id"] in allowed
                    else {"n": c.get("n"), "department_id": c["department_id"], "restricted": True}
                    for c in msg.citations
                ],
            )

    async def admin_list(
        self, admin: CurrentUser, user_id: uuid.UUID | None, limit: int
    ) -> list[AdminConversationOut]:
        """FR-ACC-14: Super Admin lists any user's conversations in the tenant."""
        async with self._sessions() as s:
            rows = await SqlConversationRepository(s).list_all(admin.tenant_id, user_id, limit)
            return [
                AdminConversationOut(
                    id=c.id, user_id=c.user_id, created_at=c.created_at, updated_at=c.updated_at
                )
                for c in rows
            ]

    async def admin_history(
        self, admin: CurrentUser, conversation_id: uuid.UUID
    ) -> list[MessageOut]:
        """FR-ACC-14: Super Admin reads any conversation in the tenant (read-only)."""
        async with self._sessions() as s:
            repo = SqlConversationRepository(s)
            conv = await repo.get_any(admin.tenant_id, conversation_id)
            if conv is None:
                raise ConversationNotFound
            return [_message_out(m) for m in await repo.messages(conv)]

    # --- Spec 017 evaluation reads (FR-EVL-14, FR-EVL-18, FR-EVL-19) ------------------------
    async def owned_assistant_message(
        self, user: CurrentUser, conversation_id: uuid.UUID, message_id: uuid.UUID
    ) -> None:
        """FR-EVL-18: raises ConversationNotFound unless the message is an assistant message
        in the user's own conversation (someone else's message is a 404)."""
        async with self._sessions() as s:
            repo = SqlConversationRepository(s)
            conv = await repo.get(user.tenant_id, user.id, conversation_id)
            msg = await repo.message(user.tenant_id, conversation_id, message_id) if conv else None
            if msg is None or msg.role != "assistant":
                raise ConversationNotFound

    async def review_turns(
        self,
        tenant_id: uuid.UUID | None = None,
        message_ids: list[uuid.UUID] | None = None,
        since: datetime | None = None,
        limit: int = 500,
    ) -> list[TurnReview]:
        """Finished assistant turns with their question, by id or newer than `since`; all
        tenants when `tenant_id` is None (the online sweep, MD-8)."""
        async with self._sessions() as s:
            rows = await SqlConversationRepository(s).assistant_turns(
                tenant_id, message_ids, since, limit
            )
        return [
            TurnReview(
                message_id=m.id,
                tenant_id=m.tenant_id,
                conversation_id=c.id,
                user_id=c.user_id,
                question=a.content,
                answer=m.content,
                intent=m.intent,
                outcome=m.outcome,
                citations=list(m.citations),
                trace_id=m.trace_id,
                created_at=m.created_at,
            )
            for m, a, c in rows
        ]

    async def start_turn(
        self, user: CurrentUser, conversation_id: uuid.UUID, content: str, scope: Scope
    ) -> TurnInput:
        """Saves the user message and builds the agent input. Raises `ConversationNotFound`
        before any streaming starts (404, AC-AGT-07)."""
        async with self._sessions() as s:
            repo = SqlConversationRepository(s)
            conv = await repo.get_for_update(user.tenant_id, user.id, conversation_id)
            if conv is None:
                raise ConversationNotFound
            history = await repo.messages(conv)
            await repo.add_message(conv, Message(role=Role.USER.value, content=content))
            await s.commit()
        mem = build_memory(_mem(history), conv.summary, self._settings.memory_recent_turns)
        return TurnInput(
            tenant_id=user.tenant_id,
            user_id=user.id,
            conversation_id=conversation_id,
            session_id=str(conversation_id),
            message=content,
            summary=mem.summary,
            recent=[HistoryTurn(role=t.role.value, content=t.content) for t in mem.recent],
            scope=scope,
        )

    async def stream_turn(
        self, user: CurrentUser, conversation_id: uuid.UUID, turn: TurnInput
    ) -> AsyncIterator[str]:
        text = ""
        done: DoneEvent | None = None
        admin = user.role == "admin"
        try:
            try:
                async for event in self._agent.run_turn(turn):
                    if isinstance(event, StepEvent):
                        yield sse("step", {"name": event.name})
                    elif isinstance(event, TokenEvent):
                        text += event.text
                        yield sse("token", {"text": event.text})
                    elif isinstance(event, TraceEvent):
                        if admin:  # BR-ATR-01: step details are Admin-only
                            yield sse("trace", {"node": event.node, "data": event.data})
                    elif isinstance(event, ErrorEvent):
                        yield sse("error", {"message": event.message})
                    elif isinstance(event, DoneEvent):
                        done = event
            except Exception as exc:  # unexpected agent failure: tell the client, keep text
                logger.warning("agent turn failed error=%s", type(exc).__name__)
                yield sse("error", {"message": LLM_DOWN_TEXT})
            if done is not None:
                # A client leaving now must not lose the finished answer.
                with anyio.CancelScope(shield=True):
                    msg_id = await self._save(user, conversation_id, done, MessageStatus.COMPLETE)
                yield sse("done", {"message_id": str(msg_id)})
        finally:
            if done is None:
                # Client left mid-stream or the agent failed: keep what was shown. Starlette
                # cancels through an anyio scope, so shield the save from that cancellation.
                with anyio.CancelScope(shield=True):
                    await self._save_interrupted(user, conversation_id, text)
        self._schedule_refresh(user, conversation_id)

    def _schedule_refresh(self, user: CurrentUser, conversation_id: uuid.UUID) -> None:
        """Refresh the rolling summary off the request path; a refresh already running for this
        conversation covers the new turn on the next one."""
        running = self._refreshing.get(conversation_id)
        if running is not None and not running.done():
            return
        task = asyncio.create_task(self._refresh_logged(user, conversation_id))
        self._refreshing[conversation_id] = task
        task.add_done_callback(lambda _: self._refreshing.pop(conversation_id, None))

    async def _refresh_logged(self, user: CurrentUser, conversation_id: uuid.UUID) -> None:
        try:
            await self._refresh_summary(user, conversation_id)
        except Exception as exc:  # memory degrades; the turn is already saved
            logger.warning("summary refresh failed error=%s", type(exc).__name__)

    async def aclose(self) -> None:
        """Let in-flight summary refreshes finish on shutdown."""
        if self._refreshing:
            await asyncio.gather(*self._refreshing.values(), return_exceptions=True)

    async def _save(
        self, user: CurrentUser, conversation_id: uuid.UUID, done: DoneEvent, status: MessageStatus
    ) -> uuid.UUID:
        async with self._sessions() as s:
            repo = SqlConversationRepository(s)
            conv = await repo.get_for_update(user.tenant_id, user.id, conversation_id)
            assert conv is not None  # noqa: S101  # checked in start_turn; no delete route
            msg = await repo.add_message(
                conv,
                Message(
                    role=Role.ASSISTANT.value,
                    content=done.answer,
                    status=status.value,
                    intent=done.intent.value,
                    outcome=done.outcome.value if done.outcome else None,
                    citations=[c.model_dump(mode="json") for c in done.citations],
                ),
            )
            await s.commit()
            return msg.id

    async def _save_interrupted(
        self, user: CurrentUser, conversation_id: uuid.UUID, text: str
    ) -> None:
        try:
            async with self._sessions() as s:
                repo = SqlConversationRepository(s)
                conv = await repo.get_for_update(user.tenant_id, user.id, conversation_id)
                if conv is None:
                    return
                await repo.add_message(
                    conv,
                    Message(
                        role=Role.ASSISTANT.value,
                        content=text,
                        status=MessageStatus.INTERRUPTED.value,
                    ),
                )
                await s.commit()
        except Exception:  # noqa: BLE001  # best effort after the client is gone
            logger.warning("conversation interrupted save failed conversation=%s", conversation_id)

    async def _refresh_summary(self, user: CurrentUser, conversation_id: uuid.UUID) -> None:
        async with self._sessions() as s:
            repo = SqlConversationRepository(s)
            conv: Conversation | None = await repo.get(user.tenant_id, user.id, conversation_id)
            if conv is None:
                return
            update = await refresh_summary(
                self._llm,
                _mem(await repo.messages(conv)),
                conv.summary,
                conv.summarized_until,
                self._settings.memory_recent_turns,
                self._settings.memory_summary_tokens,
            )
            if update is not None:
                conv.summary = update.summary
                conv.summarized_until = update.summarized_until
                await s.commit()
