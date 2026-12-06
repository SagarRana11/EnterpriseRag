"""Persistence for the auth module. Internal: other modules use auth.service."""

import uuid
from datetime import datetime
from typing import Protocol

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import RefreshToken, User


class AuthRepository(Protocol):
    async def user_by_email_for_update(self, tenant_id: uuid.UUID, email: str) -> User | None: ...
    async def user_by_id(self, user_id: uuid.UUID) -> User | None: ...
    async def add_refresh_token(self, token: RefreshToken) -> None: ...
    async def refresh_token_for_update(self, token_hash: str) -> RefreshToken | None: ...
    async def revoke_user_tokens(self, user_id: uuid.UUID, now: datetime) -> None: ...
    async def commit(self) -> None: ...


class SqlAuthRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def user_by_email_for_update(self, tenant_id: uuid.UUID, email: str) -> User | None:
        # Row lock: concurrent failed logins must not lose counter increments (FR-AUTH-12).
        stmt = (
            select(User)
            .where(User.tenant_id == tenant_id, func.lower(User.email) == email)
            .with_for_update()
        )
        return (await self._session.scalars(stmt)).one_or_none()

    async def user_by_id(self, user_id: uuid.UUID) -> User | None:
        return await self._session.get(User, user_id)

    async def add_refresh_token(self, token: RefreshToken) -> None:
        self._session.add(token)
        await self._session.flush()

    async def refresh_token_for_update(self, token_hash: str) -> RefreshToken | None:
        # Row lock: concurrent refreshes with one token serialise; the loser sees it revoked.
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
        return (await self._session.scalars(stmt)).one_or_none()

    async def revoke_user_tokens(self, user_id: uuid.UUID, now: datetime) -> None:
        await self._session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )

    async def commit(self) -> None:
        await self._session.commit()
