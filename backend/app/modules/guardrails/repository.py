"""Security event persistence (FR-GRD-09, FR-GRD-10). Every read is tenant-scoped (BR-GRD-04)."""

import uuid
from datetime import datetime
from typing import Protocol

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.guardrails.models import SecurityEvent
from app.modules.guardrails.schemas import EventFilter


class SecurityEventRepository(Protocol):
    async def add(self, events: list[SecurityEvent]) -> None: ...
    async def list(
        self,
        tenant_id: uuid.UUID,
        filters: EventFilter,
        after: tuple[datetime, uuid.UUID] | None,
        limit: int,
    ) -> list[SecurityEvent]: ...


class SqlSecurityEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, events: list[SecurityEvent]) -> None:
        self._session.add_all(events)
        await self._session.commit()

    async def list(
        self,
        tenant_id: uuid.UUID,
        filters: EventFilter,
        after: tuple[datetime, uuid.UUID] | None,
        limit: int,
    ) -> list[SecurityEvent]:
        q = select(SecurityEvent).where(SecurityEvent.tenant_id == tenant_id)
        if filters.rail is not None:
            q = q.where(SecurityEvent.rail == filters.rail)
        if filters.user_id is not None:
            q = q.where(SecurityEvent.user_id == filters.user_id)
        if filters.since is not None:
            q = q.where(SecurityEvent.created_at >= filters.since)
        if filters.until is not None:
            q = q.where(SecurityEvent.created_at < filters.until)
        if after is not None:
            # Newest first; keyset on (created_at, id) so equal timestamps page stably.
            q = q.where(tuple_(SecurityEvent.created_at, SecurityEvent.id) < tuple_(*after))
        q = q.order_by(SecurityEvent.created_at.desc(), SecurityEvent.id.desc()).limit(limit)
        return list(await self._session.scalars(q))
