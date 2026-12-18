"""Conversation persistence (FR-AGT-08, BR-AGT-05). Every read is scoped by tenant and user."""

import uuid
from typing import Protocol

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.conversation.models import Conversation, Message


class ConversationRepository(Protocol):
    async def create(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> Conversation: ...
    async def get(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None: ...
    async def get_for_update(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None: ...
    async def add_message(self, conversation: Conversation, message: Message) -> Message: ...
    async def messages(self, conversation: Conversation) -> list[Message]: ...
    async def message(
        self, tenant_id: uuid.UUID, conversation_id: uuid.UUID, message_id: uuid.UUID
    ) -> Message | None: ...
    async def list_all(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID | None, limit: int
    ) -> list[Conversation]: ...
    async def get_any(
        self, tenant_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None: ...
    async def commit(self) -> None: ...


class SqlConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, tenant_id: uuid.UUID, user_id: uuid.UUID) -> Conversation:
        conv = Conversation(id=uuid.uuid4(), tenant_id=tenant_id, user_id=user_id)
        self._session.add(conv)
        await self._session.flush()
        await self._session.refresh(conv)
        return conv

    def _owned(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Select[Conversation]:
        return select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.tenant_id == tenant_id,
            Conversation.user_id == user_id,
        )

    async def get(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None:
        conv: Conversation | None = await self._session.scalar(
            self._owned(tenant_id, user_id, conversation_id)
        )
        return conv

    async def get_for_update(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None:
        # Row lock serialises seq allocation for concurrent messages in one conversation.
        conv: Conversation | None = await self._session.scalar(
            self._owned(tenant_id, user_id, conversation_id).with_for_update()
        )
        return conv

    async def add_message(self, conversation: Conversation, message: Message) -> Message:
        """Caller holds the conversation row lock (`get_for_update`)."""
        last = await self._session.scalar(
            select(func.coalesce(func.max(Message.seq), 0)).where(
                Message.conversation_id == conversation.id
            )
        )
        message.conversation_id = conversation.id
        message.tenant_id = conversation.tenant_id
        message.seq = int(last or 0) + 1
        if message.id is None:
            message.id = uuid.uuid4()
        self._session.add(message)
        await self._session.flush()
        await self._session.refresh(message)
        return message

    async def messages(self, conversation: Conversation) -> list[Message]:
        rows = await self._session.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation.id,
                Message.tenant_id == conversation.tenant_id,
            )
            .order_by(Message.seq)
        )
        return list(rows)

    async def message(
        self, tenant_id: uuid.UUID, conversation_id: uuid.UUID, message_id: uuid.UUID
    ) -> Message | None:
        msg: Message | None = await self._session.scalar(
            select(Message).where(
                Message.id == message_id,
                Message.conversation_id == conversation_id,
                Message.tenant_id == tenant_id,
            )
        )
        return msg

    async def list_all(
        self, tenant_id: uuid.UUID, user_id: uuid.UUID | None, limit: int
    ) -> list[Conversation]:
        """FR-ACC-14: every user's conversations in the tenant, newest activity first."""
        q = select(Conversation).where(Conversation.tenant_id == tenant_id)
        if user_id is not None:
            q = q.where(Conversation.user_id == user_id)
        q = q.order_by(Conversation.updated_at.desc(), Conversation.id).limit(limit)
        return list(await self._session.scalars(q))

    async def get_any(
        self, tenant_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None:
        conv: Conversation | None = await self._session.scalar(
            select(Conversation).where(
                Conversation.tenant_id == tenant_id, Conversation.id == conversation_id
            )
        )
        return conv

    async def commit(self) -> None:
        await self._session.commit()
