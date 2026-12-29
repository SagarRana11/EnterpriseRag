"""Persistence for the auth module. Internal: other modules use auth.service."""

import uuid
from datetime import datetime
from typing import Protocol

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import RefreshToken, Role, User


class DuplicateEmailError(Exception):
    """Email already used in the tenant (unique index on lower(email))."""


class AuthRepository(Protocol):
    async def user_by_email_for_update(self, tenant_id: uuid.UUID, email: str) -> User | None: ...
    async def user_by_id(self, user_id: uuid.UUID) -> User | None: ...
    async def add_refresh_token(self, token: RefreshToken) -> None: ...
    async def refresh_token_for_update(self, token_hash: str) -> RefreshToken | None: ...
    async def revoke_user_tokens(self, user_id: uuid.UUID, now: datetime) -> None: ...
    async def add_user(self, user: User) -> None: ...
    async def list_users(self, tenant_id: uuid.UUID) -> list[User]: ...
    async def search_users(self, tenant_id: uuid.UUID, prefix: str, limit: int) -> list[User]: ...
    async def user_by_id_for_update(self, user_id: uuid.UUID) -> User | None: ...
    async def active_admin_ids_for_update(self, tenant_id: uuid.UUID) -> list[uuid.UUID]: ...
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

    async def add_user(self, user: User) -> None:
        self._session.add(user)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            await self._session.rollback()
            raise DuplicateEmailError from exc
        await self._session.refresh(user)  # load server defaults (is_active, timestamps)

    async def list_users(self, tenant_id: uuid.UUID) -> list[User]:
        stmt = select(User).where(User.tenant_id == tenant_id).order_by(User.email)
        return list(await self._session.scalars(stmt))

    async def search_users(self, tenant_id: uuid.UUID, prefix: str, limit: int) -> list[User]:
        # BR-ULK-03: `%`, `_` and `\` in the prefix match literally.
        escaped = prefix.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = (
            select(User)
            .where(
                User.tenant_id == tenant_id,
                User.is_active.is_(True),
                func.lower(User.email).like(escaped + "%", escape="\\"),
            )
            .order_by(func.lower(User.email))
            .limit(limit)
        )
        return list(await self._session.scalars(stmt))

    async def user_by_id_for_update(self, user_id: uuid.UUID) -> User | None:
        return await self._session.get(User, user_id, with_for_update=True)

    async def active_admin_ids_for_update(self, tenant_id: uuid.UUID) -> list[uuid.UUID]:
        # Locks every active Admin row so two demotions cannot both pass BR-AUTH-03.
        stmt = (
            select(User.id)
            .where(User.tenant_id == tenant_id, User.role == Role.ADMIN, User.is_active.is_(True))
            .order_by(User.id)
            .with_for_update()
        )
        return list(await self._session.scalars(stmt))

    async def commit(self) -> None:
        await self._session.commit()
